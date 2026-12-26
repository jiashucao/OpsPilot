"""只读重放既有源码执行及每次复核快照；不调用模型/环境，不生成新诊断。"""

import argparse
import asyncio
import hashlib
import json
import sqlite3
from collections import defaultdict
from copy import deepcopy
from pathlib import Path

from opspilot.feedback.review import collect_calls, execution_audit, validate_review
from opspilot.harness.agent import AgentSpec, AgentTask, TaskResponse
from opspilot.harness.execution import AgentExecution
from opspilot.harness.mock_model import response
from opspilot.harness.runtime import AgentRuntime
from opspilot.harness.tools import ToolRejected
from opspilot.orchestration.master import Feedback
from scripts.regress_scheduling_recovery import registry_from


async def regress(path):
    path = path.resolve()
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    db.execute("PRAGMA query_only=ON")
    summaries = []
    try:
        for sid, raw in db.execute("SELECT id,payload FROM sessions ORDER BY created"):
            payload = json.loads(raw)
            rows = [
                (i, r, a, step, kind, json.loads(data))
                for i, r, a, step, kind, data in db.execute(
                    "SELECT id,run_id,agent_name,step,kind,data FROM agent_events "
                    "WHERE json_extract(data,'$.session_id')=? ORDER BY id",
                    (sid,),
                )
            ]
            registry = registry_from(rows)
            attempts = {a["observation"]["run_id"]: a for a in payload["task_attempts"]}
            by_run = defaultdict(list)
            latest, starts = {}, {}
            feedback_probes = []
            planning_state = {}
            replies = {
                (r, step, d.get("call_id")): d.get("result")
                for _, r, actor, step, kind, d in rows
                if actor == "master" and kind == "tool_finished"
            }
            for eid, run, actor, step, kind, data in rows:
                if actor != "master":
                    by_run[run].append({"kind": kind, "step": step, "data": data})
                    if kind == "run_started":
                        latest[actor] = run
                        starts[run] = data
                    continue
                if kind == "llm_requested":
                    for message in data.get("messages", []):
                        text = message.get("content") or ""
                        if text.startswith("当前诊断工作状态"):
                            planning_state = json.loads(text.split("\n", 1)[1])
                if kind != "tool_requested" or data.get("name") != "submit_feedback":
                    continue
                original_reply = replies[(run, step, data["call_id"])]
                args = Feedback.model_validate_json(data["arguments"])
                target = latest[args.agent_id]
                attempt = attempts[target]
                observation = attempt["observation"]
                current_calls = collect_calls(target, by_run[target])
                all_calls = [c for r, events in by_run.items() for c in collect_calls(r, events)]
                prior = next(
                    (
                        r.get("prior_uncertainties", [])
                        for r in planning_state.get("review_requirements", [])
                        if r.get("run_id") == target
                    ),
                    [],
                )
                try:
                    review, disposition = validate_review(
                        args.review,
                        request=attempt["task"].get("evidence_request"),
                        calls=current_calls,
                        all_calls=all_calls,
                        disposition=args.disposition,
                        task_state=observation["state"],
                        completion=(observation.get("task_response") or {}).get("task_completion"),
                        prior_uncertainties=prior,
                    )
                    known = {c["evidence_ref"] for c in all_calls}
                    assert all(c["evidence_ref"] in known for c in review["citations"])
                    if disposition == "evidence_sufficient":
                        assert observation["state"] == "completed"
                        assert all(
                            c["status"] in {"answered", "answered_alternative"}
                            for c in review["checks"]
                        )
                    feedback_probes.append(
                        {
                            "event_id": eid,
                            "run_id": target,
                            "old_error": None
                            if original_reply.get("ok")
                            else original_reply.get("error"),
                            "new_rejected": False,
                            "disposition": disposition,
                            "warnings": review["warnings"],
                            "remaining_uncertainty_count": len(review["remaining_uncertainties"]),
                        }
                    )
                except ToolRejected as exc:
                    feedback_probes.append(
                        {
                            "event_id": eid,
                            "old_error": original_reply.get("error"),
                            "new_rejected": True,
                            "new_error": exc.code,
                        }
                    )
            source_probes = []
            for run, start in starts.items():
                if start["agent_spec"].get("expert_id") != "source_code" or not any(
                    "ListCodeFiles" in str(c.get("arguments", {}).get("file_path", ""))
                    for c in (start["task"].get("evidence_request") or {}).get("checks", [])
                ):
                    continue
                spec = AgentSpec.model_validate(start["agent_spec"])
                spec = spec.model_copy(
                    update={"tools": tuple(n for n in spec.tools if n in registry.names())}
                )
                execution = AgentExecution(
                    AgentRuntime(None, registry), spec, AgentTask.model_validate(start["task"])
                )
                execution.run_id = run
                pending = {}
                replayed = 0
                probe = None
                for event in by_run[run]:
                    d = event["data"]
                    if event["kind"] == "tool_requested":
                        pending[(event["step"], d["call_id"])] = d
                    elif event["kind"] == "tool_finished":
                        requested = pending.get((event["step"], d["call_id"]))
                        if not requested:
                            continue
                        expected_name = requested["name"]
                        expected_args = json.loads(requested["arguments"])
                        expected_result = deepcopy(d["result"])

                        async def recorded_only(
                            name,
                            arguments,
                            *args,
                            expected_name=expected_name,
                            expected_args=expected_args,
                            expected_result=expected_result,
                            **kwargs,
                        ):
                            assert name == expected_name and json.loads(arguments) == expected_args
                            return deepcopy(expected_result)

                        registry.execute = recorded_only
                        reply = response(name=expected_name, arguments=expected_args)
                        reply.message.tool_calls[0].id = d["call_id"]
                        execution.step = event["step"]
                        await execution.tools({"response": reply, "available": spec.tools})
                        replayed += 1
                    elif event["kind"] == "llm_responded":
                        content = (d.get("message") or {}).get("content")
                        if not content:
                            continue
                        try:
                            parsed = TaskResponse.from_answer(content)
                        except ValueError:
                            continue
                        if parsed.task_completion != "completed":
                            continue
                        outcome = await execution.receipt(
                            {"response": response(content), "repairing": False}
                        )
                        assert outcome.get("result") and outcome["result"].state == "completed"
                        audit = execution_audit(
                            start["task"].get("evidence_request"),
                            collect_calls(run, execution.events),
                        )
                        assert all(c["matched_refs"] for c in audit["checks"])
                        probe = {
                            "run_id": run,
                            "recorded_tool_returns_replayed": replayed,
                            "attempted_check_indices": sorted(execution.attempted_checks),
                            "receipt_completed_without_extra_read": True,
                            "audit_checks": audit["checks"],
                        }
                        break
                assert probe, "No completed recorded source receipt found"
                source_probes.append(probe)
            assert feedback_probes and source_probes
            assert not any(p["new_rejected"] for p in feedback_probes)
            summaries.append(
                {
                    "session_id": sid,
                    "source_probes": source_probes,
                    "feedback_snapshot_probes": feedback_probes,
                    "old_rejected_count": sum(p["old_error"] is not None for p in feedback_probes),
                    "new_snapshot_rejected_count": 0,
                }
            )
    finally:
        db.close()
    after = hashlib.sha256(path.read_bytes()).hexdigest()
    assert before == after
    return {
        "database": str(path),
        "sha256_before": before,
        "sha256_after": after,
        "source_unchanged": True,
        "sessions": summaries,
        "real_calls": 0,
        "scope": "独立重放每次历史提交前的证据快照，不模拟后续决策或重复提交状态转换；源码只交付日志已返回数据，不调用真实处理器，不重评分，不预测Token收益。",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("拒绝覆盖已有输出")
    result = asyncio.run(regress(args.database))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(
        json.dumps({"sessions": len(result["sessions"]), "real_calls": 0, "source_unchanged": True})
    )


if __name__ == "__main__":
    main()
