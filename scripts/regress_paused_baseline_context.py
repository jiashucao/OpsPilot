"""只读重建暂停基线的Master输入；验证工具结果送达，不重跑模型/工具或重评分。"""

import argparse
import hashlib
import json
import sqlite3
from collections import Counter
from contextlib import closing
from copy import deepcopy
from pathlib import Path

from pydantic import ValidationError

from opspilot.feedback.review import EvidenceReview, collect_calls, validate_review
from opspilot.harness.context import prepare_context
from opspilot.harness.evidence import decision_evidence
from opspilot.harness.tools import ToolRejected
from opspilot.orchestration.investigation import EvidenceRequest
from opspilot.orchestration.state import project_state


def state_from(messages):
    for message in messages:
        text = message.get("content") or ""
        if text.startswith("当前诊断工作状态"):
            return json.loads(text.split("\n", 1)[1])
    return {}


def latest_round(history):
    start = next(
        (i for i in range(len(history) - 1, -1, -1) if history[i]["role"] == "assistant"),
        len(history),
    )
    return history[start:]


def regress(database):
    database = database.resolve()
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    cases = []
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        for sid, status, raw in connection.execute(
            "SELECT id,status,payload FROM sessions ORDER BY created"
        ):
            payload = json.loads(raw)
            history, prefix, finished, seen_requests = [], None, set(), []
            counts, errors = Counter(), Counter()
            sizes, last_read, last_state = [], None, {}
            pending = {}
            plan_probes = []
            review_probes = []
            worker_events = {}
            for eid, run, actor, step, kind, value in connection.execute(
                """SELECT id,run_id,agent_name,step,kind,data FROM agent_events
                WHERE json_extract(data,'$.session_id')=? ORDER BY id""",
                (sid,),
            ):
                data = json.loads(value)
                if actor != "master":
                    worker_events.setdefault(run, []).append(
                        {"kind": kind, "step": step, "data": data}
                    )
                    if kind == "run_finished":
                        finished.add(run)
                    continue
                key = (run, step, data.get("call_id"))
                if kind == "llm_responded":
                    message = data.get("message")
                    if message:
                        history.append(deepcopy(message))
                elif kind == "tool_requested":
                    pending[key] = data
                    if data.get("name") == "finish_diagnosis":
                        counts["finish_requests"] += 1
                elif kind == "tool_finished":
                    requested = pending.pop(key, {})
                    result = data["result"]
                    history.append(
                        {
                            "role": "tool",
                            "tool_call_id": data["call_id"],
                            "content": json.dumps(result, ensure_ascii=False, allow_nan=False),
                        }
                    )
                    if not result.get("ok"):
                        errors[result.get("error", "unknown")] += 1
                    if data.get("name") == "read_observation":
                        counts["observation_reads"] += 1
                        last_read = bool(result.get("ok"))
                    else:
                        last_read = None
                    if data.get("name") in {"spawn_agent", "assign_task"}:
                        args = json.loads(requested.get("arguments", "{}"))
                        if args.get("evidence_request"):
                            try:
                                EvidenceRequest.model_validate(args["evidence_request"])
                                compatible = True
                            except ValidationError:
                                compatible = False
                            plan_probes.append(
                                {
                                    "request_event_id": eid,
                                    "old_error": result.get("error"),
                                    "v2_shape_compatible": compatible,
                                }
                            )
                    if data.get("name") == "submit_feedback" and result.get("error") in {
                        "evidence_quote_not_found",
                        "unknown_prior_uncertainty",
                    }:
                        args = json.loads(requested["arguments"])
                        original = args.get("review") or {}
                        migrated = deepcopy(original)
                        for citation in migrated.get("citations", []):
                            citation.pop("quote", None)  # v2的ref-only协议，不改原日志/原模型回答。
                        attempt = next(
                            (
                                a
                                for a in payload.get("task_attempts", [])
                                if a.get("agent_id") == args["agent_id"]
                                and (a.get("observation") or {}).get("run_id") in finished
                            ),
                            None,
                        )
                        verdict = "no_past_completed_receipt"
                        if attempt:
                            observation = attempt["observation"]
                            calls = collect_calls(
                                observation["run_id"], worker_events.get(observation["run_id"], [])
                            )
                            all_calls = [
                                c
                                for run_id, events in worker_events.items()
                                for c in collect_calls(run_id, events)
                            ]
                            try:
                                validate_review(
                                    EvidenceReview.model_validate(migrated),
                                    request=attempt.get("task", {}).get("evidence_request"),
                                    calls=calls,
                                    all_calls=all_calls,
                                    disposition=args.get("disposition"),
                                    task_state=observation.get("state"),
                                    completion=(observation.get("task_response") or {}).get(
                                        "task_completion"
                                    ),
                                    prior_uncertainties=[],
                                )
                                verdict = "compatible"
                            except (ValidationError, ToolRejected) as exc:
                                verdict = (
                                    exc.code if isinstance(exc, ToolRejected) else "schema_error"
                                )
                        review_probes.append(
                            {
                                "event_id": eid,
                                "old_error": result["error"],
                                "ref_only_migration_verdict": verdict,
                                "scope": "mechanical protocol migration, not model output or new diagnosis",
                            }
                        )
                elif kind == "llm_requested":
                    old = data["messages"]
                    if prefix is None:
                        prefix = [
                            deepcopy(m)
                            for m in old
                            if m["role"] in {"system", "user"}
                            and not (m.get("content") or "").startswith(
                                ("当前诊断工作状态", "上下文已生成")
                            )
                        ]
                    state = state_from(old)
                    last_state = state
                    known_runs = {a.get("run_id") for a in state.get("agents", [])} | {
                        a.get("run_id") for a in state.get("decision_evidence", [])
                    }
                    # 只恢复当时已完成且原工作视图已知道的回执，不能注入后续观察或答案。
                    available = [
                        a
                        for a in payload.get("task_attempts", [])
                        if (a.get("observation") or {}).get("run_id") in finished & known_runs
                    ]
                    if available:
                        state["decision_evidence"] = decision_evidence(available)
                    projected = project_state(state)
                    canonical = deepcopy(projected.get("decision_evidence", []))
                    sent, info = prepare_context(
                        prefix + history, 24000, state=projected, recent_blocks=1, run_id=run
                    )
                    expected = latest_round(history)
                    actual = [m for m in sent if m["role"] in {"assistant", "tool"}]
                    if actual != expected:
                        raise AssertionError("Latest complete tool round was altered or dropped")
                    visible = state_from(sent)
                    if visible.get("decision_evidence", []) != canonical:
                        raise AssertionError("Canonical evidence was changed during compression")
                    if last_read is not None:
                        label = "successful_read" if last_read else "rejected_read"
                        counts[label + "_next_requests"] += 1
                        if not any(m["role"] == "tool" for m in old):
                            counts[label + "_old_missing_tool_reply"] += 1
                        if any(m["role"] == "tool" for m in sent):
                            counts[label + "_new_reply_present"] += 1
                        last_read = None
                    counts["master_requests"] += 1
                    counts["latest_round_integrity_passed"] += 1
                    sizes.append(
                        {
                            "event_id": eid,
                            "before_message_chars": len(json.dumps(old, ensure_ascii=False)),
                            "after_message_chars": len(json.dumps(sent, ensure_ascii=False)),
                            "old_schema_chars": len(
                                json.dumps(data.get("tool_schemas") or [], ensure_ascii=False)
                            ),
                            "new_soft_target_exceeded": bool(
                                info and info.get("soft_target_exceeded")
                            ),
                        }
                    )
                    seen_requests.append(eid)
            metrics = payload.get("metrics", {})
            cases.append(
                {
                    "session_id": sid,
                    "case_id": payload["config"]["case_id"],
                    "status": status,
                    "terminal_error": payload.get("error"),
                    "report_present": bool(payload.get("report")),
                    "last_recorded_phase": last_state.get("feedback_phase"),
                    "known_tokens": metrics.get("tokens"),
                    "usage_complete": metrics.get("usage_complete"),
                    "counts": dict(counts),
                    "control_errors": dict(errors),
                    "request_sizes": sizes,
                    "recorded_plan_shape_probes": plan_probes,
                    "recorded_review_migration_probes": review_probes,
                }
            )
    after = hashlib.sha256(database.read_bytes()).hexdigest()
    if before != after:
        raise RuntimeError("Source database changed during regression")
    sizes = [r for c in cases for r in c["request_sizes"]]
    return {
        "scope": "Counterfactual context delivery and schema regression only. Uses recorded system prompt conservatively; restores only past validated receipts. No model/tool execution, new diagnosis, score, or token estimate.",
        "source_sha256_before": before,
        "source_sha256_after": after,
        "source_unchanged": True,
        "sessions": len(cases),
        "master_requests_checked": len(sizes),
        "all_latest_rounds_preserved": True,
        "before_message_chars": sum(r["before_message_chars"] for r in sizes),
        "after_message_chars": sum(r["after_message_chars"] for r in sizes),
        "compatible_previously_rejected_plans": sum(
            p["old_error"] == "invalid_arguments" and p["v2_shape_compatible"]
            for c in cases
            for p in c["recorded_plan_shape_probes"]
        ),
        "reference_only_review_probes": [
            p for c in cases for p in c["recorded_review_migration_probes"]
        ],
        "cases": cases,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError("Refusing to overwrite offline result")
    result = regress(args.database)
    with args.output.open("x") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(json.dumps({k: v for k, v in result.items() if k != "cases"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
