"""语义对比由 Master 完成；控制器只校验观测存在并保存反馈。"""

from enum import StrEnum


class FeedbackStatus(StrEnum):
    SUPPORTED = "SUPPORTED"
    CONTRADICTED = "CONTRADICTED"
    INCONCLUSIVE = "INCONCLUSIVE"
    EXECUTION_FAILED = "EXECUTION_FAILED"


class FeedbackController:
    def __init__(self, enabled=True):
        self.enabled = enabled
        self.history: list[dict] = []

    def submit(self, worker, status, reflection, replanning):
        if not self.enabled:
            raise ValueError("Feedback disabled")
        if worker.result is None or not worker.future.done():
            raise ValueError("Wait for observation before feedback")
        if status != FeedbackStatus.EXECUTION_FAILED and worker.result.get("state") != "completed":
            raise ValueError("Failed execution cannot support a hypothesis")
        item = {
            "agent_id": worker.spec.name,
            "hypothesis": worker.hypothesis,
            "expectation": worker.expectation,
            "observation": worker.result,
            "status": status.value,
            "reflection": reflection,
            "replanning": replanning,
        }
        self.history.append(item)
        return item
