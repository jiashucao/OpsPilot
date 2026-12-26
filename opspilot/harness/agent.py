"""Agent 配置与任务分离；运行结果和事件均按任务独立保存。"""

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from opspilot.harness.llm.models import TokenUsage
from opspilot.harness.timeouts import TimeoutSeconds


class AgentSpec(BaseModel):
    model_config = ConfigDict(frozen=True)
    name: str = Field(min_length=1)
    expert_id: str | None = None
    system_prompt: str = Field(min_length=1)
    tools: tuple[str, ...] = ()
    max_steps: int | None = Field(default=None, gt=0)
    tool_timeout: TimeoutSeconds = None
    max_tokens: int | None = Field(default=None, gt=0)
    summarize_at_fraction: float | None = Field(default=None, gt=0, lt=1)
    max_context_chars: int = Field(default=80000, ge=4000)
    output_format: Literal["text", "task_json"] = "text"


class AgentTask(BaseModel):
    description: str = Field(min_length=1)
    context: str = ""
    hypothesis: str = ""
    expectation: str = ""
    evidence_request: dict | None = None


class CriticalFinding(BaseModel):
    """有限长度的决定性观测；保留原文不代表程序认证其真实性。"""

    model_config = ConfigDict(extra="forbid")
    mechanism: str = Field(min_length=1, max_length=300)
    source: str = Field(min_length=1, max_length=512)
    quote: str = Field(min_length=1, max_length=600)
    assessment: Literal["supports", "refutes", "uncertain"]
    uncertainty: str = Field(max_length=240)


class TaskResponse(BaseModel):
    """子任务验收回执；证据真实性仍由Master核对。"""

    # 扩展的结构化证据也是有效数据，不能因多一个字段就丢弃整份回执。
    model_config = ConfigDict(extra="allow")

    task_completion: Literal["completed", "partial", "blocked"]
    hypothesis_status: Literal["SUPPORTED", "CONTRADICTED", "INCONCLUSIVE", "EXECUTION_FAILED"]
    summary: str = Field(min_length=1, max_length=2000)
    actual_vs_expected: str = Field(min_length=1, max_length=20000)
    evidence: list[str] = Field(max_length=50)
    gaps: list[str] = Field(max_length=50)
    critical_findings: list[CriticalFinding] = Field(default_factory=list, max_length=4)
    decision_gaps: list[Annotated[str, Field(min_length=1, max_length=300)]] = Field(
        default_factory=list, max_length=6
    )

    def decision_evidence(self):
        """新回执完整保留显式发现；旧回执摘要完整保留，不推导新的机制。"""
        from opspilot.harness.context import excerpt

        return {
            "task_completion": self.task_completion,
            "hypothesis_status": self.hypothesis_status,
            "critical_findings": [item.model_dump() for item in self.critical_findings],
            "legacy_summary": self.summary if not self.critical_findings else None,
            "decision_gaps": self.decision_gaps or [excerpt(gap, 300) for gap in self.gaps[:6]],
            "gap_count": len(self.gaps),
            "source_kind": "explicit_findings" if self.critical_findings else "legacy_summary",
            "note": "非可信观测，须核对原文；未显示的完整证据/缺口按run_id读取，不能当作已排除。",
        }

    @field_validator("actual_vs_expected", mode="before")
    @classmethod
    def preserve_structured_comparison(cls, value):
        return json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value

    @classmethod
    def from_answer(cls, text):
        from opspilot.harness.receipt_json import decode_receipt

        return cls.model_validate(decode_receipt(text))

    def brief(self):
        from opspilot.harness.context import excerpt

        return {
            "task_completion": self.task_completion,
            "hypothesis_status": self.hypothesis_status,
            "summary": excerpt(self.summary, 400),
            "actual_vs_expected": excerpt(self.actual_vs_expected, 600),
            "evidence": [excerpt(item, 200) for item in self.evidence[:3]],
            "gaps": [excerpt(item, 200) for item in self.gaps[:3]],
            "evidence_count": len(self.evidence),
            "gap_count": len(self.gaps),
            "critical_findings": [item.model_dump() for item in self.critical_findings],
            "decision_gaps": self.decision_gaps,
            "additional_fields": {
                key: excerpt(value, 200)
                for key, value in list((self.model_extra or {}).items())[:3]
            },
            "additional_field_count": len(self.model_extra or {}),
            "note": "有界回执摘录；完整回执和证据可按run_id读取，未显示不等于已验证。",
        }


class AgentState(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    EXHAUSTED = "exhausted"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class AgentEvent:
    run_id: str
    agent_name: str
    kind: str
    step: int
    data: dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(default_factory=lambda: datetime.now(UTC).isoformat())


@dataclass
class AgentResult:
    run_id: str
    state: AgentState
    answer: str | None
    steps: int
    messages: list[dict]
    events: list[AgentEvent]
    usage: TokenUsage
    usage_complete: bool
    error: str | None = None
