"""全量采集的计划、恢复与开发集偏差筛选；不修改运行中系统。"""

import hashlib
import json
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

from opspilot.evaluation.catalog import case_catalog
from opspilot.evaluation.splits import DatasetSplits
from opspilot.orchestration.service import RunConfig
from opspilot.persistence.sessions import Sessions


def source_hash():
    digest = hashlib.sha256()
    paths = (
        sorted(Path("opspilot").rglob("*.py"))
        + sorted(Path("skills").glob("*/SKILL.md"))
        + [Path("scripts/full_benchmark.py")]
    )
    for path in paths:
        digest.update(str(path).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def atomic_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2))
    temporary.replace(path)


def prepare(root, destination):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    catalog = case_catalog(root)
    if not catalog:
        raise ValueError("No cases found")
    seen = {"boutique/admission/1", "trainticket/startup/1"}
    for db in ["results/opspilot.sqlite3", "results/manual-console.sqlite3"]:
        if Path(db).is_file():
            seen.update(r.get("config", {}).get("case_id", "") for r in Sessions(db).list())
    groups = defaultdict(list)
    for case in catalog:
        groups[(case["system"], case["category"])].append(case["case_id"])
    splits = {"accumulation": [], "validation": [], "test": []}
    for group in groups.values():
        ordered = sorted(
            group, key=lambda x: hashlib.sha256(("opspilot-full-v1:" + x).encode()).hexdigest()
        )
        forced = [case for case in ordered if case in seen]
        others = [case for case in ordered if case not in seen]
        train_count = max(len(forced), int(len(group) * 0.6))
        validation_count = min(int(len(group) * 0.2), len(group) - train_count)
        extra = train_count - len(forced)
        splits["accumulation"] += forced + others[:extra]
        splits["validation"] += others[extra : extra + validation_count]
        splits["test"] += others[extra + validation_count :]
    checked = DatasetSplits.model_validate(splits)
    membership = {case: split for split, items in checked.model_dump().items() for case in items}
    config = RunConfig(
        mode="feedback",
        max_agents=4,
        concurrency=2,
    )
    # 按预注册的SHA顺序交错系统/类别，避免先跑某一类别耗尽总额度。
    cases = sorted(
        catalog, key=lambda x: hashlib.sha256(("execution:" + x["case_id"]).encode()).hexdigest()
    )
    plan = {
        "created": datetime.now(UTC).isoformat(),
        "root": str(Path(root).resolve()),
        "cases": [{**case, "split": membership[case["case_id"]]} for case in cases],
        "splits": checked.model_dump(),
        "config": config.model_dump(mode="json"),
        "source_hash": source_hash(),
        "nominal_tokens": len(cases) * config.max_tokens if config.max_tokens is not None else None,
        "analysis_policy": "Rank accumulation only; validation/test results sealed from adjustment",
        "revision_policy": "Freeze core/skills; no replacement or automatic retries; resume at case boundary",
    }
    atomic_json(destination / "plan.json", plan)
    atomic_json(
        destination / "progress.json",
        {"state": "prepared", "completed": 0, "total": len(cases), "tokens": 0},
    )
    return plan


def deviation_flags(row):
    """仅做可解释初筛，不把自然语言反思状态当真实语义距离。"""
    if row["split"] != "accumulation":
        return None
    feedback = row.get("feedback", [])
    statuses = [item["status"] for item in feedback]
    flags = []
    if "CONTRADICTED" in statuses:
        flags.append("expectation_contradicted")
    if "INCONCLUSIVE" in statuses:
        flags.append("expectation_unresolved")
    if "EXECUTION_FAILED" in statuses or row["status"] != "completed":
        flags.append("execution_incomplete")
    if not feedback:
        flags.append("no_explicit_comparison")
    evaluation = row.get("evaluation") or {}
    if evaluation and not evaluation.get("joint_accuracy"):
        flags.append("answer_mismatch")
    if row.get("evaluation_constraints", {}).get("expected_type_in_catalog") is False:
        flags.append("type_catalog_mismatch")
    if evaluation and not evaluation.get("process", {}).get("process_complete"):
        flags.append("missing_process_evidence")
    # 错误答案却SUPPORTED只是审查信号，不能据此认定每一条反馈都错误。
    if "answer_mismatch" in flags and "SUPPORTED" in statuses:
        flags.append("supported_but_answer_mismatched_review")
    return {
        "case_id": row["case_id"],
        "session_id": row["session_id"],
        "flags": flags,
        "review_priority": len(flags),
        "feedback_count": len(feedback),
        "note": "Heuristic review priority, not a semantic distance or effectiveness score",
    }


def expectation_records(events):
    requests = {}
    result = []
    for event in events:
        data = event["data"]
        key = (event["run_id"], data.get("call_id"))
        if event["kind"] == "tool_requested":
            requests[key] = data
        if event["kind"] != "tool_finished" or not data["result"].get("ok"):
            continue
        request = requests.get(key, {})
        if request.get("name") in {"spawn_agent", "assign_task"}:
            args = json.loads(request["arguments"])
            result.append(
                {
                    "agent_id": args.get("name", args.get("agent_id")),
                    "task": args.get("task"),
                    "hypothesis": args.get("hypothesis"),
                    "expectation": args.get("expectation"),
                    "evidence_gap": args.get("evidence_gap"),
                    "source_run_id": event["run_id"],
                    "call_id": data.get("call_id"),
                }
            )
    return result
