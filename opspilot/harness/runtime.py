"""Master 与 Worker 共用的 LangGraph：准备 → 模型 → 工具 / 回执。"""

import asyncio
import sys
from typing import Protocol

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langsmith import tracing_context

from opspilot.harness.agent import AgentEvent, AgentResult, AgentSpec, AgentState, AgentTask
from opspilot.harness.budget import BudgetExceeded
from opspilot.harness.execution import AgentExecution, RunState
from opspilot.harness.llm.models import LLMResponse
from opspilot.harness.tools import ToolRegistry


class ChatModel(Protocol):
    async def chat(self, messages: list, tools: list | None = None) -> LLMResponse: ...


class EventStore(Protocol):
    def append(self, event: AgentEvent) -> int | None: ...


def build_agent_graph():
    graph = StateGraph(RunState, context_schema=AgentExecution)

    async def prepare(state: RunState, runtime: Runtime[AgentExecution]):
        return await runtime.context.prepare(state)

    async def model(state: RunState, runtime: Runtime[AgentExecution]):
        return await runtime.context.model(state)

    async def tools(state: RunState, runtime: Runtime[AgentExecution]):
        return await runtime.context.tools(state)

    async def receipt(state: RunState, runtime: Runtime[AgentExecution]):
        return await runtime.context.receipt(state)

    graph.add_node("prepare", prepare)
    graph.add_node("model", model)
    graph.add_node("tools", tools)
    graph.add_node("receipt", receipt)
    graph.add_edge(START, "prepare")
    graph.add_conditional_edges("prepare", lambda s: s["next"], ["model", END])
    graph.add_conditional_edges("model", lambda s: s["next"], ["tools", "receipt", "prepare", END])
    graph.add_conditional_edges("tools", lambda s: s["next"], ["prepare", END])
    graph.add_conditional_edges("receipt", lambda s: s["next"], ["prepare", END])
    return graph.compile()


AGENT_GRAPH = build_agent_graph()


class AgentRuntime:
    def __init__(
        self,
        llm: ChatModel,
        tools: ToolRegistry,
        event_store: EventStore | None = None,
        context_provider=None,
        tools_provider=None,
        context_recent_blocks=1,
        terminal_required=False,
        continuation_provider=None,
    ):
        self.llm, self.tools, self.event_store = llm, tools, event_store
        self.context_provider, self.tools_provider = context_provider, tools_provider
        self.context_recent_blocks = context_recent_blocks
        self.terminal_required = terminal_required
        self.continuation_provider = continuation_provider
        self.events: list[AgentEvent] = []
        self.graph = AGENT_GRAPH

    async def run(self, spec: AgentSpec, task: AgentTask) -> AgentResult:
        execution = AgentExecution(self, spec, task)
        execution.record(
            "run_started",
            agent_spec=spec.model_dump(mode="json"),
            task=task.model_dump(mode="json"),
            runtime="langchain-langgraph",
            graph_nodes=["prepare", "model", "tools", "receipt"],
        )
        try:
            # 不使用默认的25次图步限制；业务限额可选，超时/取消由服务及Scheduler管理。
            with tracing_context(enabled=False):
                state = await self.graph.ainvoke(
                    {"messages": execution.messages},
                    context=execution,
                    config={"recursion_limit": sys.maxsize, "callbacks": []},
                )
            return state["result"]
        except BudgetExceeded as exc:
            return execution.finish(AgentState.EXHAUSTED, error=str(exc))["result"]
        except asyncio.CancelledError as exc:
            try:
                execution.record(
                    "run_finished", state=AgentState.CANCELLED.value, graph_path=execution.path[:]
                )
            except Exception:  # noqa: BLE001 - 持久化故障不能覆盖取消语义。
                exc.add_note("Could not persist cancellation event; in-memory event retained")
            raise
