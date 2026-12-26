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
from opspilot.harness.focus import QueryFocus
from opspilot.harness.llm.models import LLMResponse, TokenUsage
from opspilot.harness.receipts import ReceiptRepair
from opspilot.harness.source_reads import SourceReads
from opspilot.harness.text_calls import TextCallError, recover_text_calls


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
        self.continuation = None
        self.attempted_checks = set()
        self.query_focus = QueryFocus(task)
        self.source_reads = SourceReads(spec.expert_id == "source_code", spec.tools)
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
        # 工具权限由专家模板决定；Master的checks仅作建议，不裁掉执行所需工具。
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
            if self.continuation:
                if self.runtime.continuation_provider:
                    self.continuation = self.runtime.continuation_provider()
                context.append({"role": "user", "content": self.continuation})
            if self.spec.expert_id:
                context.append(
                    {
                        "role": "user",
                        "content": "本次取证进度（程序生成，不是故障结论）："
                        + json.dumps(
                            {
                                "missing_evidence": (self.task.evidence_request or {}).get(
                                    "missing_evidence",
                                    self.task.expectation or self.task.description,
                                ),
                                "attempted_check_indices": sorted(self.attempted_checks),
                                "initial_service_focus": self.query_focus.anchor,
                                "pending_source_reads": self.source_reads.pending(),
                                "remaining_checks": [
                                    {"index": i, **check}
                                    for i, check in enumerate(
                                        (self.task.evidence_request or {}).get("checks", [])
                                    )
                                    if i not in self.attempted_checks
                                ],
                            },
                            ensure_ascii=False,
                        )
                        + (
                            "\n当前无可用工具；按已有观测提交回执，未回答目标记partial或blocked。"
                            if self.task.evidence_request and not available
                            else "\n已列出的源码文件可以在当前任务继续GetSourceCode，无需再次派发。文件描述不是语句证据，读取相关文件后再回执。"
                            if self.source_reads.available()
                            else "\n只回答这个缺口；先定位对象再查相关路径，不按服务清单扫日志，新问题交回Master。"
                        ),
                    }
                )
            if closing:
                context += [
                    {
                        "role": "user",
                        "content": "已进入本任务预算收敛阶段。不要再调用工具，按原任务要求简洁汇总已观测证据、支持/反驳与缺口。不要把未查询的数据当作已排除。",
                    }
                ]
        schemas = self.runtime.tools.schemas(available)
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
        if response.finish_reason in {"stop", "tool_calls"}:
            try:
                recovered = recover_text_calls(message, f"call_text_{self.run_id}_{self.step}")
            except TextCallError as exc:
                self.record("text_tool_calls_rejected", reason=str(exc))
                if closing:
                    return self.finish(AgentState.EXHAUSTED, error="summary_requested_tools")
                self.continuation = "上次返回的是格式不完整的工具调用，不是任务回执。需要查询时用API原生tool_calls重发；不猜参数、不把调用意图当执行结果。"
                self.messages.append({"role": "user", "content": self.continuation})
                return {"next": "prepare"}
            if recovered is not None:
                self.record(
                    "text_tool_calls_recovered",
                    source="dsml_content",
                    tool_names=[c.function.name for c in recovered.tool_calls],
                    call_ids=[c.id for c in recovered.tool_calls],
                )
                message = recovered
                response = LLMResponse(message, response.usage, "tool_calls")
                if not available and not repairing and not closing:
                    self.continuation = "当前没有可用查询。上次文本中的调用仍须权限/计划校验，不能算执行证据。不要重复构造查询；仅依据已有工具返回提交JSON回执，未执行的新问题保留在gaps，必要时标partial/blocked。"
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
            matching = self.matching_checks(name, arguments)
            checks = (self.task.evidence_request or {}).get("checks", [])
            try:
                actual_arguments = json.loads(arguments)
            except ValueError:
                actual_arguments = {}
            if not isinstance(actual_arguments, dict):
                actual_arguments = {}
            source_read = self.source_reads.allows(name, actual_arguments)
            pair = (actual_arguments.get("app_name"), actual_arguments.get("file_path"))
            cached_source_read = (
                self.runtime.tools.cache_enabled
                and all(isinstance(value, str) for value in pair)
                and pair in self.source_reads.read
                and name in self.source_reads.tools
            )
            deferred = self.source_reads.matching_deferred_check(
                checks, self.attempted_checks, name, actual_arguments
            )
            if matching:
                deferred = set()
            matching.update(deferred)
            if (
                self.source_reads.enabled
                and name in self.source_reads.tools
                and not source_read
                and not cached_source_read
                and not matching
            ):
                result = {
                    "ok": False,
                    "error": "source_file_not_authorized",
                    "next_action": "只读取当前任务实际列出的同app文件，或Master明确指定的文件；不猜路径、不跨app。",
                }
            elif self.spec.expert_id and not self.query_focus.allows(actual_arguments):
                result = {
                    "ok": False,
                    "error": "investigation_scope_expansion_required",
                    "current_service": self.query_focus.anchor,
                    "next_action": "该服务未在Master任务中指定。停止按服务列表扫描；提交当前证据与缺口，由Master决定是否扩展。",
                }
            else:
                result = await self.runtime.tools.execute(
                    name,
                    arguments,
                    tuple(dict.fromkeys((*state["available"], *self.source_reads.available()))),
                    self.spec.tool_timeout,
                    source={"run_id": self.run_id, "call_id": call.id},
                )
            self.record("tool_finished", call_id=call.id, name=name, result=result)
            if self.spec.expert_id and result.get("ok"):
                self.query_focus.observed(actual_arguments)
                ref = f"{self.run_id}:{self.step}:{call.id}"
                discovered = self.source_reads.observe(name, actual_arguments, result, ref)
                if discovered:
                    self.record("source_files_discovered", files=discovered)
                if source_read:
                    pair = (actual_arguments["app_name"], actual_arguments["file_path"])
                    self.record(
                        "source_read_authorized",
                        evidence_ref=ref,
                        listed_by=self.source_reads.files[pair],
                        arguments=actual_arguments,
                        bound_check_indices=sorted(deferred),
                    )
            if self.spec.expert_id and result.get("error") not in {
                "tool_not_allowed",
                "invalid_arguments",
                "unknown_tool",
                "outside_evidence_plan",
            }:
                self.attempted_checks.update(matching)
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

    def matching_checks(self, name, arguments):
        """用相同参数Schema展开默认值，避免省略默认值被误判为计划外查询。"""
        if name not in self.runtime.tools.names():
            return set()
        schema = self.runtime.tools._tools[name].arguments
        try:
            actual = schema.model_validate_json(arguments).model_dump(mode="json")
            return {
                i
                for i, check in enumerate((self.task.evidence_request or {}).get("checks", []))
                if i not in self.attempted_checks
                and name == check["tool"]
                and actual
                == schema.model_validate(check.get("arguments", {})).model_dump(mode="json")
            }
        except ValueError:
            return set()

    async def receipt(self, state):
        self.enter("receipt")
        response = state["response"]
        content = response.message.content
        if self.runtime.terminal_required and response.finish_reason == "stop":
            # 原回答留在llm_responded中；没有执行终态工具就不能视为诊断完成。
            self.continuation = (
                self.runtime.continuation_provider()
                if self.runtime.continuation_provider
                else "尚未提交终态工具。普通文字不是完成凭据，请执行当前允许的协议动作。"
            )
            self.record("protocol_continuation_required", next_action=self.continuation)
            return {"next": "prepare"}
        if response.finish_reason != "stop" or not content:
            return self.finish(AgentState.FAILED, error="empty_response")
        if self.spec.output_format == "task_json":
            try:
                parsed = self.repair.parse(content)
                # 完成依据实际观测，不依据建议参数是否逐字执行。
                observed = any(
                    e.kind == "tool_finished" and e.data["result"].get("ok") for e in self.events
                )
                source_unread = (
                    self.spec.expert_id == "source_code"
                    and not self.source_reads.read
                    and any(
                        e.kind == "tool_finished"
                        and e.data.get("name", "").removeprefix("mcp_") == "ListCodeFiles"
                        for e in self.events
                    )
                )
                if (
                    self.spec.expert_id
                    and parsed.task_completion == "completed"
                    and (not observed or source_unread)
                ):
                    reason = "尚无成功工具观测" if not observed else "仅有文件清单，未读取源码语句"
                    parsed = parsed.model_copy(
                        update={
                            "task_completion": "partial",
                            "hypothesis_status": "INCONCLUSIVE",
                            "gaps": parsed.gaps
                            + (
                                [reason]
                                if reason not in parsed.gaps and len(parsed.gaps) < 50
                                else []
                            ),
                            "completion_limit": reason,
                        }
                    )
                    self.record("receipt_completion_downgraded", reason=reason)
                content = parsed.model_dump_json()
            except ValueError as exc:
                details = self.repair.reject(content, exc)
                self.record(
                    "receipt_validation_failed",
                    details=details,
                    repair_attempt=self.repair.attempts,
                )
                if self.repair.stalled:
                    return self.finish(AgentState.FAILED, error="receipt_repair_stalled")
                return {"next": "prepare"}
            self.record(
                "receipt_validated",
                repaired=state["repairing"],
                repair_attempts=self.repair.attempts,
            )
        return self.finish(AgentState.COMPLETED, answer=content)
