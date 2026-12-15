"""回放已生成且预检通过的单一候选；不重新生成或读取最终测试集。"""

import argparse
import asyncio
import json
from pathlib import Path
from zipfile import ZipFile

from opspilot.config import Settings
from opspilot.environments.cloudops import CloudOpsEnvironment
from opspilot.evaluation.cloudops import CloudOpsEvaluator
from opspilot.evaluation.splits import DatasetSplits
from opspilot.evolution.engine import EvolutionEngine
from opspilot.evolution.replay import validate_candidate
from opspilot.evolution.skills import validate_evolution_policy
from opspilot.harness.llm.client import LLMClient
from opspilot.orchestration.service import DiagnosisService, RunConfig
from scripts.check_feedback_effect import save
from scripts.feedback_ablation import source_digest


async def replay(directory):
    directory = Path(directory)
    plan = json.loads((directory / "plan.json").read_text())
    ready = json.loads((directory / "READY.json").read_text())
    if source_digest() != plan["source_hash"]:
        raise RuntimeError("Source differs from frozen candidate plan")
    if (directory / "progress.json").exists():
        raise RuntimeError("Existing replay records; do not automatically repeat paid runs")
    with ZipFile(directory / "source.zip", "a") as archive:
        archive.write(__file__, "scripts/replay_skill_candidate.py")
    service = DiagnosisService(directory / "sessions.sqlite3")
    row = service.skills.get(ready["version"])
    validate_evolution_policy(row["markdown"])
    splits = DatasetSplits(
        accumulation=plan["sources"], validation=plan["validation"] + plan["confirmation"], test=[]
    )
    config = RunConfig.model_validate(plan["config"])
    settings = Settings().model_copy(
        update={
            "llm_model": plan["model"],
            "llm_timeout": plan["request_timeout"],
            "llm_max_retries": 0,
            "llm_max_output_tokens": None,
        }
    )
    evaluator = CloudOpsEvaluator("/Users/jiashucao/code/Cloud-OpsBench")
    records = []

    async def evaluate(case, markdown):
        if source_digest() != plan["source_hash"]:
            raise RuntimeError("Frozen source changed")
        arm = "candidate" if markdown == row["markdown"] else "baseline"
        print("START " + case + " " + arm, flush=True)
        env = CloudOpsEnvironment(
            "/Users/jiashucao/code/Cloud-OpsBench", case, evaluator.query(case)
        )
        async with LLMClient(settings) as task_model:
            result = await service.run(
                task_model,
                env,
                config.model_copy(update={"case_id": case}),
                skill_overrides=[markdown] if markdown else None,
            )
        reference = evaluator.reference(case)
        report = result.get("report") or {}
        score = int(
            report.get("component") == reference["fault_object"]
            and report.get("fault_type") == reference["root_cause"]
        )
        record = {
            "case_id": case,
            "arm": arm,
            "session_id": result["id"],
            "status": result["status"],
            "score": score,
            "problem_family": reference["root_cause"],
            "model_calls": result["metrics"]["model_calls"],
            "metrics": result["metrics"],
            "report": result.get("report"),
            "error": result.get("error"),
        }
        records.append(record)
        save(directory / f"run-{len(records)}.json", record)
        save(directory / "progress.json", {"finished": len(records), "planned": 16})
        print(
            "DONE "
            + json.dumps(
                {k: record[k] for k in ["case_id", "arm", "status", "score", "model_calls"]}
            ),
            flush=True,
        )
        failures = [
            e["data"]
            for e in service.events.session_events(result["id"])
            if e["kind"] == "llm_failed"
        ]
        blocked = any(
            e.get("error_category") == "connection_error"
            or e.get("http_status") in {401, 402, 403, 429}
            for e in failures
        )
        if result["status"] != "completed" and blocked:
            save(
                directory / "INTERRUPTED.json",
                {
                    "reason": "provider_access_unavailable",
                    "session_id": result["id"],
                    "error_codes": [
                        {"category": e.get("error_category"), "http_status": e.get("http_status")}
                        for e in failures
                    ],
                    "no_automatic_retry": True,
                },
            )
            raise RuntimeError("Provider unavailable; incomplete batch preserved")
        return record

    result = await validate_candidate(
        EvolutionEngine(service),
        ready["version"],
        splits,
        evaluate,
        confirmation_ids=plan["confirmation"],
    )
    result.update(
        {
            "plan": plan,
            "version": service.skills.get(ready["version"]),
            "generation": [
                r
                for r in service.sessions.list()
                if r.get("config", {}).get("split") == "evolution"
            ],
            "source_unchanged": source_digest() == plan["source_hash"],
        }
    )
    save(directory / "RESULT.json", result)
    print(
        "FINAL " + json.dumps({k: result[k] for k in ["accepted", "validation", "confirmation"]}),
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory")
    args = parser.parse_args()
    try:
        asyncio.run(replay(args.directory))
    except KeyboardInterrupt:
        print("STOPPED: interrupted replay preserved; no automatic retry", flush=True)
