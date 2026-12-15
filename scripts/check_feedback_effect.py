"""小样本成对真实检查；先固定案例和源码，全部执行结束后才读取参考答案。"""

import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from zipfile import ZipFile

from opspilot.config import Settings
from opspilot.environments.cloudops import CloudOpsEnvironment
from opspilot.evaluation.cloudops import CloudOpsEvaluator
from opspilot.harness.llm.client import LLMClient
from opspilot.orchestration.service import DiagnosisService, RunConfig
from scripts.feedback_ablation import paired_config, source_digest

# 固定取已冻结30例基线名单的前两例；不按开启反馈后的表现替换。
CASES = ["boutique/codedefect/7", "boutique/scheduling/150"]
ORDERS = [("dynamic", "feedback"), ("feedback", "dynamic")]


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2))


def effect_counts(history):
    return {
        "feedback_count": len(history),
        "contradicted": sum(f["status"] == "CONTRADICTED" for f in history),
        "inconclusive": sum(f["status"] == "INCONCLUSIVE" for f in history),
        "followups_reviewed": sum(f.get("disposition") == "followup_reviewed" for f in history),
        "unresolved": sum(f.get("action_state") != "closed" for f in history),
        "evidence_sufficient": sum(f.get("disposition") == "evidence_sufficient" for f in history),
        "limited_closures": sum(
            f.get("disposition") in {"unverifiable", "execution_blocked"} for f in history
        ),
    }


async def experiment(root, cases=None, protocol=None):
    cases = list(cases or CASES)
    orders = (
        [ORDERS[index % 2] for index, _ in enumerate(cases)]
        if protocol
        else [ORDERS[CASES.index(case)] for case in cases]
    )
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    directory = Path("results") / ("feedback-effect-" + stamp)
    directory.mkdir(parents=True, exist_ok=False)
    settings = Settings().model_copy(update={"llm_max_retries": 0, "llm_max_output_tokens": 8192})
    base = RunConfig(mode="dynamic", split="accumulation", max_agents=4, concurrency=2)
    plan = {
        "cases": cases,
        "orders": orders,
        "config": base.model_dump(mode="json"),
        "source_hash": source_digest(),
        "model": settings.llm_model,
        "sdk_retries": 0,
        "max_output_tokens": 8192,
        "notes": [
            f"{len(cases)}-case pilot, one repetition, no statistical significance claim",
            "shared source and configuration; explicit feedback mode only differs",
            "no gold accessed during diagnosis; evaluation only after all runs",
            "historical 30-case baseline remains unchanged; no failed-case replacements",
        ],
    }
    save(directory / "plan.json", plan)
    if protocol:
        plan["protocol"] = protocol
        save(directory / "plan.json", plan)
    with ZipFile(directory / "source_at_execution.zip", "w") as archive:
        for path in (
            sorted(Path("opspilot").rglob("*.py"))
            + sorted(Path("skills").glob("*/SKILL.md"))
            + [Path(__file__)]
        ):
            archive.write(path, str(path))
    service = DiagnosisService(directory / "sessions.sqlite3")
    evaluator = CloudOpsEvaluator(root)
    rows = []
    print("PLAN_SAVED " + str(directory), flush=True)
    async with LLMClient(settings) as model:
        for case, order in zip(cases, orders, strict=True):
            for mode in order:
                if source_digest() != plan["source_hash"]:
                    raise RuntimeError("Source changed during experiment")
                print(f"START {case} {mode}", flush=True)
                env = CloudOpsEnvironment(root, case, evaluator.query(case))
                row = await service.run(model, env, paired_config(base, case, mode))
                result = {
                    "case_id": case,
                    "mode": mode,
                    "session_id": row["id"],
                    "status": row["status"],
                    "error": row.get("error"),
                    "report": row.get("report"),
                    "metrics": row["metrics"],
                    "effect": effect_counts(row.get("feedback", [])),
                    "feedback": row.get("feedback", []),
                }
                rows.append(result)
                save(directory / f"run-{len(rows)}.json", result)
                save(
                    directory / "progress.json", {"completed": len(rows), "planned": 2 * len(cases)}
                )
                print(
                    "DONE "
                    + json.dumps({k: result[k] for k in ["case_id", "mode", "status", "effect"]}),
                    flush=True,
                )
    # 所有运行结束后，可信评测端才读取标准答案，未通过任何通道返回Agent。
    for result in rows:
        reference = evaluator.reference(result["case_id"])
        report = result["report"] or {}
        component = report.get("component") == reference["fault_object"]
        fault_type = report.get("fault_type") == reference["root_cause"]
        result["final_score"] = {
            "component": int(component),
            "fault_type": int(fault_type),
            "joint": int(component and fault_type),
        }
        result["reference_after_execution"] = reference
    summary = {
        mode: {
            "n": len(group := [r for r in rows if r["mode"] == mode]),
            "completed": sum(r["status"] == "completed" for r in group),
            "joint_correct": sum(r["final_score"]["joint"] for r in group),
            "tokens": sum(r["metrics"]["tokens"] for r in group),
            "model_calls": sum(r["metrics"]["model_calls"] for r in group),
            "elapsed_seconds": sum(r["metrics"]["elapsed_seconds"] for r in group),
        }
        for mode in ["dynamic", "feedback"]
    }
    save(
        directory / "summary.json",
        {
            "plan": plan,
            "runs": rows,
            "summary": summary,
            "source_unchanged": source_digest() == plan["source_hash"],
        },
    )
    print("FINAL " + json.dumps(summary), flush=True)
    return directory


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--real", action="store_true", required=True)
    parser.add_argument("--root", default="/Users/jiashucao/code/Cloud-OpsBench")
    parser.add_argument("--case", choices=CASES, action="append")
    args = parser.parse_args()
    try:
        asyncio.run(experiment(args.root, args.case))
    except KeyboardInterrupt:
        print(
            "STOPPED: active session cancellation and partial usage persisted; batch incomplete",
            flush=True,
        )
