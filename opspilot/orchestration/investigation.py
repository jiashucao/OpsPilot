"""补查围绕可区分候选的证据问题；只验证计划，不执行工具或判断根因。"""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic_core import PydanticCustomError

from opspilot.harness.tools import ToolRejected
from opspilot.orchestration.experts import EXPERT_BY_ID, ExpertId

EVIDENCE_REQUEST_VERSION = "evidence-request-v3"
ShortText = Annotated[str, Field(min_length=1, max_length=300)]


class EvidenceCheck(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)
    tool: str = Field(min_length=1, max_length=100)
    arguments: dict = Field(default_factory=dict, max_length=16)
    target: ShortText
    outcomes: dict[str, ShortText] = Field(
        default_factory=dict,
        max_length=5,
        description="可选短标签→预期观测，不需逐字复制候选文本；仅是预期，不是事实",
    )


class EvidenceRequest(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)
    missing_evidence: str = Field(default="", max_length=2000)
    candidates: list[ShortText] = Field(default_factory=list, max_length=5)
    expert_id: ExpertId | None = None
    checks: list[EvidenceCheck] = Field(default_factory=list, max_length=4)
    if_unavailable: ShortText = "无法取得观测时保留缺口，不把预期当作事实"

    @model_validator(mode="after")
    def distinct_candidates(self):
        if len(set(self.candidates)) != len(self.candidates):
            raise PydanticCustomError("duplicate_candidates", "Candidates must be distinct")
        return self


def validate_request(request, expert_id, registry):
    if request.expert_id is not None and request.expert_id != expert_id:
        raise ToolRejected("evidence_expert_mismatch", expected_expert_id=expert_id)
    allowed = EXPERT_BY_ID[expert_id].available_tools(registry.names())
    for check in request.checks:
        if check.tool not in allowed:
            raise ToolRejected(
                "evidence_tool_unavailable",
                expert_id=expert_id,
                tool=check.tool,
                available_tools=list(allowed),
                next_action="选择确有权限的专家或明确关闭为无法验证，不能发明工具",
            )
        # Master计划只提供建议；参数以专家实际调用时的工具Schema为准。
        # 不执行查询、不替模型猜参数，也不把建议转成执行权限。
    return {**request.model_dump(), "expert_id": expert_id, "execution_policy": "goal"}


def request_ledger(attempts):
    return [
        {
            "attempt_id": item.get("attempt_id"),
            "agent_id": item.get("agent_id"),
            "source_feedback_id": item.get("source_feedback_id"),
            "source_run_id": item.get("source_run_id"),
            "state": (item.get("observation") or {}).get("state", "running"),
            "request": item["task"]["evidence_request"],
        }
        for item in attempts
        if item.get("task", {}).get("evidence_request")
    ]


INVESTIGATION_GUIDANCE = (
    """补查由Master说明证据目标和负责专家：task/evidence_gap写清对象、缺什么证据、要区分什么。
evidence_request可选，最小只需missing_evidence；candidates、checks、if_unavailable可按需补充。
checks只是查询建议，不是工具白名单、逐步执行脚本或完成条件；不要求提前填写工具参数/未知文件路径。
专家在固定专业权限和任务对象范围内自主选择工具，实际执行时严格校验参数和来源。发现新对象/跨专业问题交回Master，不按全量服务清单扫描。
source_code先ListCodeFiles，再读取同app实际列出的相关文件；同一文件可回答多个问题，不为每个问题重复读取。
完成应说明取得了什么观测、哪些目标仍未回答；缺快照或失败写partial/blocked和gaps，不强行补齐建议查询。
assign_task沿用现有专家权限；跨专业使用另一专家，不能改变已有实例权限。
"""
    + """通用调查方向（只在观测支持时使用，不是每案必跑流程）：
- 工作负载存在但Service等对象缺失：workload_config核对配额、准入和创建事件，区分未创建/被阻止与下游DNS症状。
- 特定HTTP路径404且TCP可达：service_network核对网关路径匹配、转发目标和配置，不能直接归因为DNS。
- 服务延迟但Pod Ready/TCP可连：区分进程耗时与网络性能，TCP成功不能排除延迟/丢包；需要同时间窗判别观测。
- 日志表明处理路径内部停顿：有源码工具时交source_code核对实际语句，区分忙等、阻塞和下游等待；不可用则保留缺口。
不得依据案例ID、目录类别或评测答案选专家或补写预期结果。
"""
)
