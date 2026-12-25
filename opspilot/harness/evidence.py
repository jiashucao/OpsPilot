"""从已验收回执建立可追溯的关键证据台账；不生成事实、不访问答案。"""

from opspilot.harness.agent import TaskResponse


def decision_evidence(attempts):
    ledger, seen = [], set()
    for attempt in attempts:
        observation = attempt.get("observation") or {}
        receipt = observation.get("task_response")
        if not receipt:
            continue
        run_id = observation.get("run_id")
        key = (attempt.get("agent_id"), run_id)
        if key in seen:
            continue
        seen.add(key)
        ledger.append(
            {
                "agent_id": attempt.get("agent_id"),
                "expert_id": attempt.get("expert_id"),
                "run_id": run_id,
                "attempt_id": attempt.get("attempt_id"),
                **TaskResponse.model_validate(receipt).decision_evidence(),
            }
        )
    return ledger
