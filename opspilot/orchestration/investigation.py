"""补查围绕可区分候选的证据问题；只验证计划，不执行工具或判断根因。"""

from typing import Annotated

import jsonschema
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic_core import PydanticCustomError

from opspilot.harness.tools import ToolRejected
from opspilot.orchestration.experts import EXPERT_BY_ID, ExpertId

EVIDENCE_REQUEST_VERSION = "evidence-request-v2"
ShortText = Annotated[str, Field(min_length=1, max_length=300)]


class EvidenceCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    tool: str = Field(min_length=1, max_length=100)
    arguments: dict = Field(default_factory=dict, max_length=16)
    target: ShortText
    outcomes: dict[str, ShortText] = Field(
        default_factory=dict,
        max_length=5,
        description="可选短标签→预期观测，不需逐字复制候选文本；仅是预期，不是事实",
    )


class EvidenceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    missing_evidence: ShortText
    candidates: list[ShortText] = Field(min_length=2, max_length=5)
    expert_id: ExpertId
    checks: list[EvidenceCheck] = Field(min_length=1, max_length=4)
    if_unavailable: ShortText

    @model_validator(mode="after")
    def distinct_candidates(self):
        if len(set(self.candidates)) != len(self.candidates):
            raise PydanticCustomError("duplicate_candidates", "Candidates must be distinct")
        return self


def validate_request(request, expert_id, registry):
    if request.expert_id != expert_id:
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
        # 只验证公开参数Schema，不额外执行诊断处理器；Master控制调用仍按原账本计数。
        # 原输入不进入错误正文。
        tool = registry._tools[check.tool]
        try:
            if tool.input_schema is not None:
                jsonschema.validate(check.arguments, tool.input_schema)
            tool.arguments.model_validate(check.arguments)
        except (ValueError, jsonschema.ValidationError):
            raise ToolRejected(
                "evidence_tool_arguments_invalid",
                tool=check.tool,
                next_action="用inspect_diagnostic_tools核对参数Schema，再提交证据请求",
            ) from None
    return request.model_dump()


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


INVESTIGATION_GUIDANCE = """补查必须按缺失的判别证据制定evidence_request：missing_evidence、至少两个仍待区分的candidates、
负责的expert_id、checks（实际工具名、有效arguments、目标/时间窗target，可选短标签outcomes）及if_unavailable。
checks的outcomes仅是待验证预期，不能当作观测；工具可调用不代表快照一定有数据。
source_code任务含ListCodeFiles时，专家可以在同一任务读取实际列出的同app文件；不需要预先猜路径或为GetSourceCode再消耗一轮派发。未知路径时只计划ListCodeFiles，把要读的机制写在target，不要在file_path里填占位文本。
不确定参数时用inspect_diagnostic_tools按名称读取公开Schema，不发起诊断查询；不盲猜参数，不重复读取已知Schema。
assign_task中的expert_id在evidence_request里必须与现有实例一致；跨专业用另一可用专家，不能改变已有实例权限。
证据足够时可关闭反馈；工具无法提供判别证据时明确unverifiable/execution_blocked，不为了凑补查调用而发明工具。
通用调查方向（只在观测支持时使用，不是每案必跑流程）：
- 工作负载存在但Service等对象缺失：workload_config核对配额、准入和创建事件，区分未创建/被阻止与下游DNS症状。
- 特定HTTP路径404且TCP可达：service_network核对网关路径匹配、转发目标和配置，不能直接归因为DNS。
- 服务延迟但Pod Ready/TCP可连：区分进程耗时与网络性能，TCP成功不能排除延迟/丢包；需要同时间窗判别观测。
- 日志表明处理路径内部停顿：有源码工具时交source_code核对实际语句，区分忙等、阻塞和下游等待；不可用则保留缺口。
不得依据案例ID、目录类别或评测答案选专家或补写预期结果。
"""
