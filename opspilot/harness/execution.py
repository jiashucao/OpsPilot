"""LangGraph 节点实现：上下文、模型、工具、回执各自只完成一项工作。"""

import asyncio
import json
from typing import TypedDict
from uuid import uuid4

from langgraph.graph import END

from opspilot.harness.agent import AgentEvent, AgentResult, AgentState
from opspilot.harness.budget import BudgetExceeded
from opspilot.harness.context import prepare_context
from opspilot.harness.errors import model_error_details
from opspilot.harness.llm.models import LLMResponse, TokenUsage
from opspilot.harness.receipts import ReceiptRepair


class RunState(TypedDict, total=False):
    messages: list[dict]
    response: LLMResponse
    available: tuple[str, ...]
    closing: bool
    repairing: bool
    result: AgentResult
    next: str


class AgentExecution:
    """每次调用独立的上下文；图负责跳转，这里只实现各节点的工作。"""

    def __init__(self, runtime, spec, task):
        self.runtime, self.spec = runtime, spec
        self.task = task
        self.schemas = runtime.tools.schemas(spec.tools)
        self.run_id, self.step, self.node = uuid4().hex, 0, "start"
        self.path = []
        self.events, self.usage, self.usage_complete = [], TokenUsage(0, 0, 0), True
        self.repair = ReceiptRepair()
        self.messages = [{"role": "system", "content": spec.system_prompt}]
        if task.context:
            self.messages.append({"role": "user", "content": task.context})
        self.messages.append({"role": "user", "content": task.description})
        if task.hypothesis or task.expectation:
            self.messages.append(
                {
                    "role": "user",
                    "content": "Master的待验证命题与验收预期（可能被观测反驳，不能当作事实）：\n"
                    + json.dumps(
                        {"hypothesis": task.hypothesis, "expectation": task.expectation},
                        ensure_ascii=False,
                    ),
                }
            )

    def enter(self, node):
        self.node = node
        self.path.append(node)

    def record(self, kind, **data):
        event = AgentEvent(
            self.run_id,
            self.spec.name,
            kind,
            self.step,
            {
                **data,
                "graph_node": self.node,
                **({"expert_id": self.spec.expert_id} if self.spec.expert_id else {}),
            },
        )
        self.events.append(event)
        self.runtime.events.append(event)
        if self.runtime.event_store is not None:
            self.runtime.event_store.append(event)

    def finish(self, state, answer=None, error=None):
        self.record("run_finished", state=state.value, error=error, graph_path=self.path[:])
        return {
            "next": END,
            "messages": self.messages,
            "result": AgentResult(
                self.run_id,
                state,
                answer,
                self.step,
                self.messages,
                self.events,
                self.usage,
                self.usage_complete,
                error,
            ),
        }

    async def prepare(self, state):
        self.enter("prepare")
        if self.spec.max_steps is not None and self.step >= self.spec.max_steps:
            return self.finish(AgentState.EXHAUSTED, error="max_steps_reached")
        self.step += 1
        await asyncio.sleep(0)
        closing = (
            self.spec.summarize_at_fraction is not None
            and any(m["role"] == "tool" for m in self.messages)
            and (
                (
                    self.spec.max_tokens is not None
                    and self.usage.total_tokens
                    >= self.spec.max_tokens * self.spec.summarize_at_fraction
                )
                or self.step == self.spec.max_steps
            )
        )
        if (
            self.spec.max_tokens is not None
            and self.usage.total_tokens >= self.spec.max_tokens
            and not closing
        ):
            return self.finish(AgentState.EXHAUSTED, error="agent_token_budget_reached")
        available = (
            tuple(self.runtime.tools_provider()) if self.runtime.tools_provider else self.spec.tools
        )
        if not set(available).issubset(self.spec.tools):
            raise ValueError("Dynamic tool selection cannot grant new permissions")
        return {
            "available": available,
            "closing": closing,
            "repairing": self.repair.context is not None,
            "next": "model",
        }

    async def model(self, state):
        self.enter("model")
        repairing, closing = state["repairing"], state["closing"]
        available = () if repairing else state["available"]
        if repairing:
            context = self.repair.context
            self.repair.attempts += 1
        else:
            context, compaction = prepare_context(
                self.messages,
                self.spec.max_context_chars,
                state=self.runtime.context_provider() if self.runtime.context_provider else None,
                recent_blocks=self.runtime.context_recent_blocks
                if self.runtime.context_provider
                else None,
                run_id=self.run_id,
                task_request=self.task.evidence_request,
            )
            if compaction:
                self.record("context_compacted", **compaction)
            if closing:
                context += [
                    {
                        "role": "user",
                        "content": "已进入本任务预算收敛阶段。不要再调用工具，按原任务要求简洁汇总已观测证据、支持/反驳与缺口。不要把未查询的数据当作已排除。",
                    }
                ]
        schemas = (
            self.runtime.tools.schemas(available) if self.runtime.tools_provider else self.schemas
        )
        self.record(
            "llm_requested",
            messages=context,
            phase="receipt_repair" if repairing else "summary" if closing else "execution",
            repair_attempt=self.repair.attempts,
            available_tools=list(available),
            tool_schema_chars=0
            if closing or repairing
            else len(json.dumps(schemas, ensure_ascii=False)),
            tool_schemas=None if closing or repairing else schemas or None,
            supplied_tool_names=[]
            if closing or repairing
            else [item["function"]["name"] for item in schemas],
        )
        try:
            response = await self.runtime.llm.chat(
                messages=context, tools=None if repairing or closing else schemas or None
            )
        except BudgetExceeded as exc:
            return self.finish(AgentState.EXHAUSTED, error=str(exc))
        except Exception as exc:  # noqa: BLE001 - 不记录原始异常中的凭据。
            self.record("llm_failed", **model_error_details(exc))
            return self.finish(
                AgentState.FAILED,
                error="receipt_repair_failed" if repairing else "llm_request_failed",
            )
        if response.usage is None:
            self.usage_complete = False
        else:
            self.usage.input_tokens += response.usage.input_tokens
            self.usage.output_tokens += response.usage.output_tokens
            self.usage.total_tokens += response.usage.total_tokens
        self.record(
            "llm_responded",
            finish_reason=response.finish_reason,
            usage=vars(response.usage) if response.usage else None,
            message=response.message.model_dump(mode="json", exclude_none=True),
        )
        message = response.message
        if not repairing or not message.tool_calls:
            self.messages.append(
                message.model_dump(
                    include={"role", "content", "tool_calls", "refusal"}, exclude_none=True
                )
            )
        if response.finish_reason not in {"stop", "tool_calls"}:
            return self.finish(AgentState.FAILED, error="incomplete_response")
        if repairing and message.tool_calls:
            self.record("receipt_repair_rejected", reason="tools_not_allowed")
            return {"next": "prepare"}
        if closing and message.tool_calls:
            return self.finish(AgentState.EXHAUSTED, error="summary_requested_tools")
        if any(call.type != "function" for call in message.tool_calls or []):
            return self.finish(AgentState.FAILED, error="unsupported_tool_call")
        return {
            "response": response,
            "messages": self.messages,
            "available": available,
            "next": "tools" if message.tool_calls else "receipt",
        }

    async def tools(self, state):
        self.enter("tools")
        terminal = None
        for call in state["response"].message.tool_calls:
            name, arguments = call.function.name, call.function.arguments
            self.record("tool_requested", call_id=call.id, name=name, arguments=arguments)
            result = await self.runtime.tools.execute(
                name,
                arguments,
                state["available"],
                self.spec.tool_timeout,
                source={"run_id": self.run_id, "call_id": call.id},
            )
            self.record("tool_finished", call_id=call.id, name=name, result=result)
            self.messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": json.dumps(result, ensure_ascii=False, allow_nan=False),
                }
            )
            if result.get("ok") and self.runtime.tools.is_terminal(name):
                terminal = json.dumps(result["data"], ensure_ascii=False)
        if terminal is not None:
            return self.finish(AgentState.COMPLETED, answer=terminal)
        return {"next": "prepare", "messages": self.messages}

    async def receipt(self, state):
        self.enter("receipt")
        response = state["response"]
        content = response.message.content
        if response.finish_reason != "stop" or not content:
            return self.finish(AgentState.FAILED, error="empty_response")
        if self.spec.output_format == "task_json":
            try:
                content = self.repair.parse(content).model_dump_json()
            except ValueError as exc:
                details = self.repair.reject(content, exc)
                self.record(
                    "receipt_validation_failed",
                    details=details,
                    repair_attempt=self.repair.attempts,
                )
                return {"next": "prepare"}
            self.record(
                "receipt_validated",
                repaired=state["repairing"],
                repair_attempts=self.repair.attempts,
            )
        return self.finish(AgentState.COMPLETED, answer=content)
