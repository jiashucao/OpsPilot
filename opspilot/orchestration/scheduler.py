"""Star 调度器：只有 Master 可创建/分配/取消工作；子 Agent 不持有调度工具。"""

import asyncio
import json
from copy import deepcopy
from dataclasses import dataclass
from uuid import uuid4

from opspilot.feedback.review import collect_calls, execution_audit
from opspilot.harness.agent import AgentSpec, AgentTask, TaskResponse
from opspilot.harness.context import excerpt
from opspilot.harness.runtime import AgentRuntime
from opspilot.harness.tools import ToolRejected


@dataclass
class Worker:
    spec: AgentSpec
    task: AgentTask
    hypothesis: str
    expectation: str
    future: asyncio.Task | None = None
    result: dict | None = None
    attempt_id: str = ""


class Scheduler:
    def __init__(
        self, model, registry, store, *, max_agents=8, concurrency=3, timeout=90, policy=None
    ):
        self.model, self.registry, self.store = model, registry, store
        self.policy = policy
        self.round_index = self.round_dispatches = 0
        self.round_closed = False
        self.round_start_evidence = 0
        self.last_round_gained = True
        self.unique_evidence = set()
        self.max_agents, self.timeout = max_agents, timeout
        self.semaphore = asyncio.Semaphore(concurrency)
        self.workers: dict[str, Worker] = {}
        self.active = self.peak = self.created = 0
        self.evidence: list[dict] = []
        self.observations: dict[str, dict] = {}
        self.attempts: dict[str, dict] = {}

    def spawn(self, spec, task, hypothesis="", expectation="", evidence_gap="", reuse_reason=""):
        if spec.name in self.workers or self.created >= self.max_agents:
            raise ToolRejected("agent_creation_limit_or_duplicate", max_agents=self.max_agents)
        self.registry.schemas(spec.tools)
        self._admit(
            spec.tools,
            new=True,
            evidence_gap=evidence_gap,
            reuse_reason=reuse_reason,
            expert_id=spec.expert_id,
        )
        worker = Worker(spec, task, hypothesis, expectation)
        self.workers[spec.name] = worker
        self.created += 1
        self._start(worker)
        return {"agent_id": spec.name, "state": "scheduled"}

    def convergence_reason(self):
        if not self.policy or not self.policy.enabled:
            return None
        budget = getattr(self.model, "budget", None)
        if (
            budget
            and budget.max_tokens is not None
            and (budget.max_tokens - budget.tokens) / budget.max_tokens
            <= self.policy.report_reserve_fraction
        ):
            return "report_budget_reserve"
        if (
            self.round_closed
            and self.policy.stop_without_new_evidence
            and not self.last_round_gained
        ):
            return "no_new_evidence"
        if self.round_closed and self.round_index >= self.policy.max_replanning_rounds:
            return "replanning_limit"
        return None

    def _admit(self, tools, *, new, evidence_gap="", reuse_reason="", expert_id=None):
        if not self.policy or not self.policy.enabled:
            return
        reason = self.convergence_reason()
        if reason:
            raise ToolRejected(reason, next_action="等待现有任务、记录反馈并提交带不确定性的报告")
        index = self.round_index + int(self.round_closed)
        count = 0 if self.round_closed else self.round_dispatches
        limit = self.policy.initial_agents if index == 0 else self.policy.additions_per_round
        if count >= limit:
            raise ToolRejected("round_dispatch_limit", next_action="先 wait_agents 收集本轮结果")
        if index > 0:
            if not evidence_gap.strip():
                raise ToolRejected("evidence_gap_required", field="evidence_gap")
            if new and not reuse_reason.strip():
                raise ToolRejected("reuse_reason_required", field="reuse_reason")
            reusable = [
                key
                for key, w in self.workers.items()
                if w.future.done()
                and set(tools).issubset(w.spec.tools)
                and w.spec.expert_id == expert_id
            ]
            if new and self.policy.prefer_reuse and reusable:
                raise ToolRejected(
                    "reuse_available_agent", agent_ids=reusable, next_action="assign_task"
                )
        if self.round_closed:
            self.round_index = index
            self.round_dispatches = 0
            self.round_start_evidence = len(self.unique_evidence)
            self.round_closed = False
        self.round_dispatches += 1

    def _start(self, worker):
        worker.attempt_id = uuid4().hex
        attempt_id = worker.attempt_id
        self.attempts[attempt_id] = {
            "attempt_id": attempt_id,
            "agent_id": worker.spec.name,
            "expert_id": worker.spec.expert_id,
            "task": worker.task.model_dump(),
            "hypothesis": worker.hypothesis,
            "expectation": worker.expectation,
        }

        async def execute():
            runtime = None
            try:
                async with self.semaphore:
                    self.active += 1
                    self.peak = max(self.peak, self.active)
                    try:
                        async with asyncio.timeout(self.timeout):
                            runtime = AgentRuntime(self.model, self.registry, self.store)
                            result = await runtime.run(
                                worker.spec,
                                worker.task.model_copy(
                                    update={
                                        "hypothesis": worker.hypothesis,
                                        "expectation": worker.expectation,
                                    }
                                ),
                            )
                        worker.result = {
                            "state": result.state.value,
                            "answer": result.answer,
                            "run_id": result.run_id,
                            "error": result.error,
                            "partial_evidence": [
                                {
                                    "tool": event.data["name"],
                                    "excerpt": excerpt(event.data["result"].get("data"), 500),
                                }
                                for event in result.events
                                if event.kind == "tool_finished" and event.data["result"].get("ok")
                            ][-6:]
                            if result.answer is None
                            else [],
                        }
                        if result.answer:
                            try:
                                worker.result["task_response"] = TaskResponse.from_answer(
                                    result.answer
                                ).model_dump()
                            except ValueError:
                                # 保留原始回答，不把无回执误报为无观测。
                                worker.result["response_error"] = "invalid_task_response"
                        if worker.spec.output_format == "task_json":
                            # 原始文本在llm_responded事件中，不重复传入Master上下文。
                            worker.result["answer"] = None
                            if not worker.result.get("task_response"):
                                worker.result.update(
                                    state="failed",
                                    error=result.error or "invalid_task_response",
                                    response_error="invalid_task_response",
                                )
                                worker.result["partial_evidence"] = [
                                    {
                                        "tool": event.data["name"],
                                        "excerpt": excerpt(event.data["result"].get("data"), 500),
                                    }
                                    for event in result.events
                                    if event.kind == "tool_finished"
                                    and event.data["result"].get("ok")
                                ][-6:]
                        for event in result.events:
                            if event.kind == "tool_finished" and event.data["result"].get("ok"):
                                self.unique_evidence.add(
                                    json.dumps(
                                        {
                                            "tool": event.data["name"],
                                            "data": event.data["result"].get("data"),
                                        },
                                        sort_keys=True,
                                        ensure_ascii=False,
                                    )
                                )
                                self.evidence.append(
                                    {
                                        "agent_id": worker.spec.name,
                                        "run_id": result.run_id,
                                        **event.data,
                                    }
                                )
                        self.observations[result.run_id] = {
                            "result": worker.result,
                            "evidence": [e for e in self.evidence if e["run_id"] == result.run_id],
                        }
                    finally:
                        self.active -= 1
            except TimeoutError:
                worker.result = {"state": "failed", "error": "worker_timeout"}
            except asyncio.CancelledError:
                worker.result = {"state": "cancelled"}
                raise
            except Exception:  # noqa: BLE001 - worker 边界隔离，结果交还 Master。
                worker.result = {"state": "failed", "error": "worker_failed"}
            finally:
                if worker.result is not None:
                    if runtime is not None and runtime.events:
                        run_id = runtime.events[0].run_id
                        worker.result.setdefault("run_id", run_id)
                        calls = collect_calls(run_id, runtime.events, self.registry)
                        worker.result["evidence_audit"] = execution_audit(
                            worker.task.evidence_request, calls
                        )
                        observation = self.observations.setdefault(
                            run_id, {"result": worker.result, "evidence": []}
                        )
                        observation["tool_calls"] = calls
                    worker.result["attempt_id"] = attempt_id
                    self.attempts[attempt_id]["observation"] = deepcopy(worker.result)

        worker.future = asyncio.create_task(execute(), name=worker.spec.name)

    def assign(self, agent_id, task, hypothesis="", expectation="", evidence_gap=""):
        worker = self.workers[agent_id]
        if not worker.future.done():
            raise ToolRejected("agent_busy", next_action="wait_agents")
        self._admit(
            worker.spec.tools, new=False, evidence_gap=evidence_gap, expert_id=worker.spec.expert_id
        )
        worker.task, worker.hypothesis, worker.expectation = task, hypothesis, expectation
        worker.result = None
        self._start(worker)
        return {"agent_id": agent_id, "state": "scheduled"}

    async def wait(self, agent_ids):
        selected = [self.workers[key] for key in agent_ids or self.workers]
        await asyncio.gather(*(w.future for w in selected), return_exceptions=True)
        if (
            not self.round_closed
            and self.round_dispatches
            and all(w.future.done() for w in self.workers.values())
        ):
            self.last_round_gained = len(self.unique_evidence) > self.round_start_evidence
            self.round_closed = True
        return {w.spec.name: w.result for w in selected}

    async def cancel(self, agent_id):
        worker = self.workers[agent_id]
        worker.future.cancel()
        await asyncio.gather(worker.future, return_exceptions=True)
        if worker.result is None:
            worker.result = {"state": "cancelled"}
        return {"agent_id": agent_id, "state": "cancelled"}

    async def terminate(self, agent_id):
        result = await self.cancel(agent_id)
        del self.workers[agent_id]
        return result

    def list(self):
        return [
            {
                "agent_id": key,
                "spec": w.spec.model_dump(),
                "task": w.task.model_dump(),
                "hypothesis": w.hypothesis,
                "expectation": w.expectation,
                "state": (w.result or {}).get("state", "running"),
            }
            for key, w in self.workers.items()
        ]

    async def close(self):
        for w in self.workers.values():
            if not w.future.done():
                w.future.cancel()
        await asyncio.gather(*(w.future for w in self.workers.values()), return_exceptions=True)
