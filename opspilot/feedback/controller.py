"""Master 负责语义比较；控制器绑定任务、观测和后续动作，不接触评测答案。"""

from copy import deepcopy
from enum import StrEnum
from uuid import uuid4


class FeedbackStatus(StrEnum):
    SUPPORTED = "SUPPORTED"
    CONTRADICTED = "CONTRADICTED"
    INCONCLUSIVE = "INCONCLUSIVE"
    EXECUTION_FAILED = "EXECUTION_FAILED"


class FeedbackController:
    def __init__(self, enabled=True):
        self.enabled = enabled
        self.history: list[dict] = []

    def submit(
        self,
        worker,
        status,
        reflection,
        replanning,
        *,
        run_id=None,
        disposition=None,
        evidence_review=None,
    ):
        if not self.enabled:
            raise ValueError("Feedback disabled")
        if worker.result is None or not worker.future.done():
            raise ValueError("Wait for observation before feedback")
        if run_id is not None and run_id != worker.result.get("run_id"):
            raise ValueError(
                "Observation does not match current task; do not judge a reused agent's old run"
            )
        requested_status = status
        if worker.result.get("state") != "completed":
            # 执行状态由程序可确定，不要求模型先猜中枚举才能处理故障。
            # 保留模型原判断供审查；不能把调用失败当作支持/反驳环境假设。
            status = FeedbackStatus.EXECUTION_FAILED
            if disposition == "evidence_sufficient":
                raise ValueError(
                    "Failed task requires followup or an explicit execution_blocked/unverifiable closure"
                )
        attempt_id = worker.result.get("attempt_id") or worker.result.get("run_id")
        if any(f["attempt_id"] == attempt_id for f in self.history):
            raise ValueError("Task attempt already reviewed")
        response = worker.result.get("task_response", {})
        if disposition is None:
            disposition = (
                "evidence_sufficient"
                if status == FeedbackStatus.SUPPORTED
                and response.get("task_completion", "completed") == "completed"
                else "followup"
            )
        item = {
            "feedback_id": uuid4().hex,
            "attempt_id": attempt_id,
            "agent_id": worker.spec.name,
            "hypothesis": worker.hypothesis,
            "expectation": worker.expectation,
            "observation": deepcopy(worker.result),
            "status": status.value,
            "requested_status": requested_status.value,
            "reflection": reflection,
            "replanning": replanning,
            "evidence_review": deepcopy(evidence_review),
            "action_state": "pending" if disposition == "followup" else "closed",
            "disposition": disposition,
            "closure_reason": replanning if disposition != "followup" else None,
            "followup_attempt_id": None,
            "evidence_request": deepcopy(
                getattr(getattr(worker, "task", None), "evidence_request", None)
            ),
        }
        # 补查必须经过新的语义比较才算兑现；失败/不确定的补查会产生新的未决项。
        for previous in self.history:
            if previous["followup_attempt_id"] == attempt_id:
                previous.update(
                    action_state="closed",
                    disposition="followup_reviewed",
                    closure_reason="Supplementary observation reviewed",
                    next_feedback_id=item["feedback_id"],
                )
        self.history.append(item)
        return item

    def select_followup(self, agent_id, feedback_id=None):
        if not self.enabled:
            if feedback_id:
                raise ValueError("Feedback disabled")
            return None
        pending = [f for f in self.history if f["action_state"] == "pending"]
        if feedback_id:
            selected = [f for f in pending if f["feedback_id"] == feedback_id]
            if not selected:
                raise ValueError("Feedback is absent or no longer pending")
            return selected[0]
        candidates = [f for f in pending if f["agent_id"] == agent_id]
        if not candidates and len(pending) == 1:
            candidates = pending
        if len(candidates) > 1:
            raise ValueError("Specify feedback_id to identify the evidence gap")
        return candidates[0] if candidates else None

    def link(self, item, worker):
        if item:
            item.update(action_state="awaiting_review", followup_attempt_id=worker.attempt_id)

    def close(self, feedback_id, disposition, reason, *, evidence_review=None):
        item = next((f for f in self.history if f["feedback_id"] == feedback_id), None)
        if item is None or item["action_state"] == "closed":
            raise ValueError("Feedback absent or already closed")
        if item["action_state"] == "awaiting_review":
            raise ValueError("Review supplementary task observation before closing")
        item.update(action_state="closed", disposition=disposition, closure_reason=reason)
        if evidence_review is not None:
            item["closure_review"] = deepcopy(evidence_review)
        return item

    def unresolved(self):
        return [f for f in self.history if f["action_state"] != "closed"]

    def summary(self):
        # 新动作账本只传引用与状态；反思文本已在有界feedback摘录中，避免双份上下文。
        return [
            {
                k: f.get(k)
                for k in (
                    "feedback_id",
                    "attempt_id",
                    "agent_id",
                    "action_state",
                    "disposition",
                    "followup_attempt_id",
                    "next_feedback_id",
                )
            }
            for f in self.history
            if f.get("feedback_id")
        ]
