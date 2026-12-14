"""真实小样本消融：固定三例/两组，失败不替换，不把答案送入诊断。"""

import argparse
import asyncio
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

from opspilot.config import Settings
from opspilot.environments.cloudops import CloudOpsEnvironment
from opspilot.evaluation.cloudops import CloudOpsEvaluator
from opspilot.harness.llm.client import LLMClient
from opspilot.orchestration.service import DiagnosisService, RunConfig

CASES = ["boutique/admission/8", "boutique/startup/1", "boutique/service/1"]


def source_digest():
    digest = hashlib.sha256()
    files = sorted(Path("opspilot").rglob("*.py")) + sorted(Path("skills").glob("*/SKILL.md"))
    for path in files:
        digest.update(str(path).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def paired_config(base, case_id, mode):
    return RunConfig.model_validate(
        {**base.model_dump(mode="json"), "mode": mode, "case_id": case_id}
    )


def summarize(rows):
    summary = {}
    for mode in ["dynamic", "feedback"]:
        group = [r for r in rows if r["mode"] == mode]
        if not group:
            continue
        summary[mode] = {
            "n": len(group),
            "completed": sum(r["status"] == "completed" for r in group),
            "component_correct": sum(r["evaluation"]["component_accuracy"] for r in group),
            "type_correct": sum(r["evaluation"]["fault_type_accuracy"] for r in group),
            "joint_correct": sum(r["evaluation"]["joint_accuracy"] for r in group),
            "process_complete": sum(r["evaluation"]["process"]["process_complete"] for r in group),
            "mean_milestone_coverage": sum(
                r["evaluation"]["process"]["milestone_coverage_score"] for r in group
            )
            / len(group),
            "means": {
                key: sum(r["metrics"][key] for r in group) / len(group)
                for key in [
                    "tokens",
                    "model_calls",
                    "tool_calls",
                    "elapsed_seconds",
                    "agents_created",
                    "diagnostic_executed_calls",
                ]
            },
        }
    return summary


async def experiment(args):
    root = Path(args.root)
    for case in CASES:
        if not (root / "benchmark" / case / "tool_cache.json").is_file():
            raise ValueError("Predeclared case absent; do not substitute after observing results")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    directory = Path("results") / ("feedback-ablation-" + stamp)
    directory.mkdir(parents=True, exist_ok=False)
    service = DiagnosisService("results/manual-console.sqlite3")
    settings = Settings().model_copy(update={"llm_max_retries": 0})
    base = RunConfig(
        max_tokens=100000,
        worker_max_tokens=24000,
        max_model_calls=24,
        max_agents=4,
        concurrency=2,
        timeout=240,
        split="demo",
    )
    plan = {
        "created": stamp,
        "model": settings.llm_model,
        "cases": CASES,
        "config": base.model_dump(mode="json"),
        "orders": [["dynamic", "feedback"], ["feedback", "dynamic"], ["dynamic", "feedback"]],
        "source_hash": source_digest(),
        "repetitions": 1,
        "seed": None,
        "notes": [
            "single small pilot; admission/8 was used during development",
            "no statistical significance claim; no evolution input",
            "only explicit feedback changes; implicit LLM reasoning cannot be disabled",
            "no retries or replacement of failed cases; temperature/provider defaults unchanged",
        ],
    }
    (directory / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2))
    print("PLAN_SAVED " + str(directory), flush=True)
    evaluator = CloudOpsEvaluator(root)
    rows = []
    async with LLMClient(settings) as model:
        for index, case in enumerate(CASES):
            for mode in plan["orders"][index]:
                if sum(r["metrics"]["tokens"] for r in rows) >= 650000:
                    raise RuntimeError("Pilot cumulative usage stop threshold reached")
                if source_digest() != plan["source_hash"]:
                    raise RuntimeError("Source changed during paired experiment")
                print(f"START {case} {mode}", flush=True)
                config = paired_config(base, case, mode)
                environment = CloudOpsEnvironment(root, case, evaluator.query(case))
                row = await service.run(model, environment, config)
                events = service.events.session_events(row["id"])
                score = evaluator.evaluate(case, row.get("report"), events)
                service.sessions.put(row["id"], row["status"], {**row, "evaluation": score})
                result = {
                    "session_id": row["id"],
                    "case_id": case,
                    "mode": mode,
                    "status": row["status"],
                    "error": row["error"],
                    "metrics": row["metrics"],
                    "evaluation": score,
                    "feedback_count": len(row.get("feedback", [])),
                }
                rows.append(result)
                (directory / (str(len(rows)) + ".json")).write_text(
                    json.dumps(result, ensure_ascii=False, indent=2)
                )
                (directory / "summary.json").write_text(
                    json.dumps(
                        {"plan": plan, "runs": rows, "summary": summarize(rows)},
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                print(
                    "DONE "
                    + json.dumps(
                        {k: result[k] for k in ["case_id", "mode", "status", "error", "session_id"]}
                    )
                    + " "
                    + json.dumps(
                        {
                            "tokens": row["metrics"]["tokens"],
                            "joint": score["joint_accuracy"],
                            "process": score["process"]["process_complete"],
                        }
                    ),
                    flush=True,
                )
    print("FINAL " + json.dumps(summarize(rows), ensure_ascii=False), flush=True)
    return directory


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--real", action="store_true", required=True)
    parser.add_argument("--root", default="/Users/jiashucao/code/Cloud-OpsBench")
    args = parser.parse_args()
    asyncio.run(experiment(args))
