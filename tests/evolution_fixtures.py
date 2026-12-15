"""漏检是显式确认的合成失败，不把正确的Mock任务伪装成学习信号。"""

from opspilot.environments.mock import MockEnvironment
from opspilot.evolution.learning import record_missed_issue
from opspilot.harness.mock_model import MockModel
from opspilot.orchestration.service import RunConfig


class MissedPoolModel(MockModel):
    @staticmethod
    def report():
        report = MockModel.report()
        report.update(fault_type="unknown", summary="已取得观测但未能定位根因。")
        return report


async def missed_pool_source(service, case_id="a"):
    row = await service.run(
        MissedPoolModel(),
        MockEnvironment(),
        RunConfig(mode="dynamic", split="accumulation", case_id=case_id),
    )
    record_missed_issue(
        service,
        row["id"],
        {
            "confirmed": True,
            "confirmed_by": "human",
            "problem_family": "connection_pool_exhaustion",
            "missed_problem": "调用方连接池耗尽",
            "failure_kind": "misinterpreted_evidence",
            "failure_reason": "日志已含连接池耗尽证据，但输出仍为unknown。",
            "corrective_check": "对照调用方连接池利用率与数据库容量，不将获取连接超时直接归因于数据库饱和。",
            "evidence": "connection pool exhausted",
        },
    )
    return service.sessions.get(row["id"])
