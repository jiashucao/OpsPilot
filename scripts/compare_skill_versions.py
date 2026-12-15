"""冻结同一候选，修复Harness后新旧两组重跑；记录实际Skill注入，禁止混用旧Harness基线。"""

import argparse
import asyncio
import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from zipfile import ZipFile

from opspilot.config import Settings
from opspilot.environments.cloudops import CloudOpsEnvironment
from opspilot.evaluation.cloudops import CloudOpsEvaluator
from opspilot.evolution.skills import parse_skill
from opspilot.harness.llm.client import LLMClient
from opspilot.orchestration.service import DiagnosisService, RunConfig
from scripts.check_feedback_effect import save
from scripts.feedback_ablation import source_digest
from scripts.report_skill_trial import report
from scripts.skill_learning_trial import compare, export_versions, score_run, stop_provider_failure


async def run(source, version, *, resume=None):
    source = Path(source)
    parent_plan = json.loads((source / "plan.json").read_text())
    candidate = json.loads((source / "versions" / f"v{version}" / "version.json").read_text())
    baseline = [
        {**parse_skill(p.read_text()), "markdown": p.read_text()}
        for p in sorted((source / "versions" / "v0").glob("*.md"))
    ]
    overrides = [item["markdown"] for item in baseline]
    updated = [m for m in overrides if parse_skill(m)["name"] != candidate["name"]] + [
        candidate["markdown"]
    ]
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    directory = Path(resume or "results/skill-verified-" + stamp)
    if not resume:
        directory.mkdir(exist_ok=False)
    service = DiagnosisService(directory / "sessions.sqlite3")
    provenance = {
        **json.loads(candidate["provenance"]),
        "frozen_source_database": str(source / "sessions.sqlite3"),
        "frozen_source_version": version,
        "regenerated": False,
    }
    if resume:
        matches = [v for v in service.skills.versions() if v["digest"] == candidate["digest"]]
        if len(matches) != 1:
            raise ValueError("Frozen candidate differs")
        local_version = matches[0]["id"]
    else:
        local_version = service.skills.propose(candidate["markdown"], provenance)
        export_versions(service, directory, baseline)
    config = RunConfig.model_validate(parent_plan["config"])
    settings = Settings().model_copy(
        update={
            "llm_model": parent_plan["model"],
            "llm_timeout": 120,
            "llm_max_retries": 0,
            "llm_max_output_tokens": None,
        }
    )
    cases = parent_plan["cases"]
    plan = {
        **parent_plan,
        "source_hash": source_digest(),
        "learning_source": str(source),
        "candidate_digest": candidate["digest"],
        "candidate_regenerated": False,
        "orders": [
            ["baseline", "candidate"] if i % 2 == 0 else ["candidate", "baseline"]
            for i in range(len(cases))
        ],
        "harness_correction": "Require explicit relevant Skill selection; persist actual prompt injection digest",
        "old_harness_results_are_not_the_control": True,
    }
    if resume:
        plan = json.loads((directory / "plan.json").read_text())
        if (
            plan["source_hash"] != source_digest()
            or plan["candidate_digest"] != candidate["digest"]
        ):
            raise ValueError("Frozen core/candidate differs")
        save(
            directory / ("resume-" + stamp + ".json"),
            {
                "failed_arms_are_not_retried": True,
                "reason": "continue only unexecuted arms after isolated provider connection error",
            },
        )
    else:
        save(directory / "plan.json", plan)
    with ZipFile(
        directory / ("resume-source-" + stamp + ".zip" if resume else "source.zip"), "w"
    ) as archive:
        for p in (
            sorted(Path("opspilot").rglob("*.py"))
            + sorted(Path("skills").glob("*/SKILL.md"))
            + [Path(__file__), Path("scripts/skill_learning_trial.py")]
        ):
            archive.write(p, str(p))
    with sqlite3.connect(
        (source / "sessions.sqlite3").resolve().as_uri() + "?mode=ro", uri=True
    ) as db:
        prior = [
            {"id": sid, "status": status, **json.loads(payload)}
            for sid, status, payload in db.execute("SELECT id,status,payload FROM sessions")
        ]
    learning = [
        r
        for r in prior
        if r.get("role") == "offline_accumulation_review"
        or r.get("config", {}).get("split") == "evolution"
    ]
    if not resume:
        save(
            directory / "prior_trial_cost.json",
            {
                "source": str(source),
                "all_sessions": [
                    {"id": r["id"], "status": r["status"], "metrics": r.get("metrics")}
                    for r in prior
                ],
                "learning_cost_counted_once": True,
                "old_aborted_and_unloaded_skill_runs_preserved": True,
            },
        )
    evaluator = CloudOpsEvaluator("/Users/jiashucao/code/Cloud-OpsBench")
    rows = (
        [
            json.loads(p.read_text())
            for p in sorted(directory.glob("run-*.json"), key=lambda p: int(p.stem.split("-")[1]))
        ]
        if resume
        else []
    )
    print("DIRECTORY " + str(directory), flush=True)
    try:
        for i, case in enumerate(cases):
            for arm in plan["orders"][i]:
                if any(r["case_id"] == case and r["arm"] == arm for r in rows):
                    print("SKIP_PERSISTED_ARM " + arm + " " + case, flush=True)
                    continue
                if source_digest() != plan["source_hash"]:
                    raise RuntimeError("Frozen diagnostic source changed")
                print("START " + arm + " " + case, flush=True)
                async with LLMClient(settings) as model:
                    result = await service.run(
                        model,
                        CloudOpsEnvironment(evaluator.root, case, evaluator.query(case)),
                        config.model_copy(update={"case_id": case}),
                        skill_overrides=overrides if arm == "baseline" else updated,
                    )
                evaluation = score_run(evaluator, service, result)
                events = service.events.session_events(result["id"])
                selected = [e["data"] for e in events if e["kind"] == "skills_loaded"]
                expected_digest = (
                    candidate["digest"]
                    if arm == "candidate"
                    else next(
                        (
                            hashlib.sha256(m.encode()).hexdigest()
                            for m in overrides
                            if parse_skill(m)["name"] == candidate["name"]
                        ),
                        None,
                    )
                )
                loaded_count = sum(
                    s["digest"] == expected_digest for e in selected for s in e["skills"]
                )
                row = {
                    "case_id": case,
                    "arm": arm,
                    "session_id": result["id"],
                    "status": result["status"],
                    "evaluation": evaluation,
                    "report": result.get("report"),
                    "error": result.get("error"),
                    "metrics": result["metrics"],
                    "skill_versions": [local_version] if arm == "candidate" else [0],
                    "skill_injection": {
                        "expected_digest": expected_digest,
                        "matching_worker_count": loaded_count,
                        "events": selected,
                    },
                }
                service.sessions.put(
                    result["id"], result["status"], {**result, "evaluation": evaluation}
                )
                rows.append(row)
                save(directory / f"run-{len(rows)}.json", row)
                save(
                    directory / "progress.json", {"completed": len(rows), "planned": 2 * len(cases)}
                )
                print(
                    "DONE "
                    + json.dumps(
                        {
                            "case": case,
                            "arm": arm,
                            "joint": evaluation["joint_accuracy"],
                            "status": result["status"],
                            "skill_loaded_workers": loaded_count,
                            "metrics": result["metrics"],
                        }
                    ),
                    flush=True,
                )
                stop_provider_failure(service, result["id"])
                if not loaded_count:
                    raise RuntimeError(
                        "Compared Skill was not loaded; do not attribute effects to Skill"
                    )
        result = {
            "plan": plan,
            "runs": rows,
            "versions": [local_version],
            "learning_sessions": learning,
            "comparison": compare(
                [r for r in rows if r["arm"] == "baseline"],
                [r for r in rows if r["arm"] == "candidate"],
            ),
            "reason": "paired_frozen_versions_with_verified_injection",
            "active_versions": service.skills.active(),
        }
        save(directory / "RESULT.json", result)
        report(directory)
        print("FINAL " + json.dumps(result["comparison"]), flush=True)
    except BaseException as exc:  # noqa: BLE001 - 中断归档，不记录API异常正文。
        save(
            directory / ("INTERRUPTED-" + stamp + ".json" if resume else "INTERRUPTED.json"),
            {"type": type(exc).__name__, "runs": rows, "no_automatic_retry": True},
        )
        raise RuntimeError("Stopped; raw errors withheld, partial runs preserved") from None


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source")
    parser.add_argument("--version", type=int, default=1)
    parser.add_argument("--resume", help="仅继续未执行配对，已失败的配对不重跑")
    args = parser.parse_args()
    asyncio.run(run(args.source, args.version, resume=args.resume))
