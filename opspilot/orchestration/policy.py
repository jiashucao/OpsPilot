"""可配置的确定性委派门禁；不代替 Master 判断根因。"""

from pydantic import BaseModel, Field


class DelegationPolicy(BaseModel):
    enabled: bool = True
    initial_agents: int = Field(default=2, ge=1, le=10)
    additions_per_round: int = Field(default=1, ge=1, le=5)
    max_replanning_rounds: int = Field(default=2, ge=0, le=10)
    prefer_reuse: bool = True
    stop_without_new_evidence: bool = True
    report_reserve_fraction: float = Field(default=0.25, ge=0, lt=1)
