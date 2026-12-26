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
from opspilot.harness.source_reads import SourceReads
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
        self, model, registry, store, *, max_agents=8, concurrency=3, timeout=None, policy=None
    ):
        self.model, self.registry, self.store = model, registry, store
        self.policy = policy
        self.round_index = self.round_dispatches = 0
        self.round_closed = False
        self.round_start_evidence = 0
        self.last_round_gained = True
        self.unique_evidence = set()
        self.max_agents, self.timeout = max_agents, timeout
        self.concurrency = concurrency
        self.semaphore = asyncio.Semaphore(concurrency)
        self.workers: dict[str, Worker] = {}
        self.active = self.peak = self.created = 0
        self.evidence: list[dict] = []
        self.observations: dict[str, dict] = {}
        self.attempts: dict[str, dict] = {}
        self._recorded_tool_calls = set()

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
            task=task,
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
            and self.policy.max_replanning_rounds is not None
            and self.round_index >= self.policy.max_replanning_rounds
        ):
            return "replanning_limit"
        return None

    def _admit(self, tools, *, new, evidence_gap="", reuse_reason="", expert_id=None, task=None):
        if not self.policy or not self.policy.enabled:
            return
        reason = self.convergence_reason()
        if reason:
            raise ToolRejected(reason, next_action="等待现有任务、记录反馈并提交带不确定性的报告")
        index = self.round_index + int(self.round_closed)
        count = 0 if self.round_closed else self.round_dispatches
        limit = self.policy.initial_agents if index == 0 else self.policy.additions_per_round
        if limit is not None and count >= limit:
            raise ToolRejected("round_dispatch_limit", next_action="先 wait_agents 收集本轮结果")
        if not self.available_slots():
            raise ToolRejected(
                "concurrency_slots_full", next_action="并发槽位已满，收集任务后再选择独立取证问题。"
            )
        if task is not None and self.overlaps_active_plan(task):
            raise ToolRejected(
                "overlapping_investigation",
                next_action="这些查询正在执行，复用该任务的结果；新增任务需有独立的缺失证据。",
            )
        if (
            self.round_closed
            and not self.last_round_gained
            and self.policy.stop_without_new_evidence
            and self.registry.cache_enabled
            and task is not None
            and self.plan_already_observed(task)
        ):
            raise ToolRejected(
                "repeated_evidence_plan",
                next_action="该静态查询已成功返回；改查未取得的判别证据，或明确保留缺口收口。",
            )
        if index > 0:
            if not evidence_gap.strip():
                raise ToolRejected("evidence_gap_required", field="evidence_gap")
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
                        self.record_observation(worker, runtime.events)
                    worker.result["attempt_id"] = attempt_id
                    self.attempts[attempt_id]["observation"] = deepcopy(worker.result)

        worker.future = asyncio.create_task(execute(), name=worker.spec.name)

    def query_key(self, name, arguments):
        schema = self.registry._tools[name].arguments
        value = schema.model_validate(arguments).model_dump(mode="json")
        return json.dumps({"tool": name, "arguments": value}, sort_keys=True, ensure_ascii=False)

    def available_slots(self):
        return max(
            0,
            self.concurrency
            - sum(
                getattr(w, "future", None) is not None and not w.future.done()
                for w in self.workers.values()
            ),
        )

    def plan_keys(self, task):
        try:
            return {
                self.query_key(c["tool"], c.get("arguments", {}))
                for c in (task.evidence_request or {}).get("checks", [])
            }
        except (ValueError, KeyError):
            return set()

    def overlaps_active_plan(self, task):
        planned = self.plan_keys(task)
        running = set().union(
            *(
                self.plan_keys(w.task)
                for w in self.workers.values()
                if w.future is not None and not w.future.done()
            )
        )
        return bool(planned) and planned.issubset(running)

    def plan_already_observed(self, task):
        checks = (task.evidence_request or {}).get("checks", [])
        if not checks:
            return False  # 不能从未知计划推断环境已经无可查证据。
        known = {e.get("query_key") for e in self.evidence}
        try:
            for check in checks:
                if self.query_key(check["tool"], check.get("arguments", {})) not in known:
                    return False
                if check["tool"].removeprefix("mcp_") == "ListCodeFiles":
                    app = check.get("arguments", {}).get("app_name")
                    for observation in self.observations.values():
                        for item in observation.get("pending_source_reads", []):
                            if item["app_name"] == app and not any(
                                self.query_key(
                                    name, {"app_name": app, "file_path": item["file_path"]}
                                )
                                in known
                                for name in self.registry.names()
                                if name.removeprefix("mcp_") == "GetSourceCode"
                            ):
                                return False
        except (ValueError, KeyError):
            return False  # 参数错误交给正式校验，不误报没有新证据。
        return True

    def record_observation(self, worker, events):
        """所有结束路径共用：先入账成功返回，再记录失败状态与尚未验证的缺口。"""
        run_id = events[0].run_id
        worker.result.setdefault("run_id", run_id)
        calls = collect_calls(run_id, events, self.registry)
        call_index = {c["evidence_ref"]: c for c in calls}
        requests = {}
        sources = SourceReads(worker.spec.expert_id == "source_code", worker.spec.tools)
        for event in events:
            data = event.data
            key = (event.step, data.get("call_id"))
            if event.kind == "tool_requested":
                try:
                    requests[key] = json.loads(data["arguments"])
                except ValueError:
                    requests[key] = {}
            if event.kind != "tool_finished" or not data["result"].get("ok"):
                continue
            ref = f"{run_id}:{event.step}:{data['call_id']}"
            args = requests.get(key, {})
            sources.observe(data["name"], args, data["result"], ref)
            identity = (run_id, *key)
            if identity in self._recorded_tool_calls:
                continue
            self._recorded_tool_calls.add(identity)
            self.unique_evidence.add(
                json.dumps(
                    {"tool": data["name"], "data": data["result"].get("data")},
                    sort_keys=True,
                    ensure_ascii=False,
                )
            )
            self.evidence.append(
                {
                    "agent_id": worker.spec.name,
                    "run_id": run_id,
                    "evidence_ref": ref,
                    "query_key": self.query_key(data["name"], args),
                    **data,
                }
            )
        evidence = [e for e in self.evidence if e["run_id"] == run_id]
        if not worker.result.get("task_response"):
            worker.result["partial_evidence"] = [
                {
                    "tool": e["name"],
                    "evidence_ref": e["evidence_ref"],
                    "excerpt": excerpt(e["result"].get("data"), 500),
                    "quality": call_index[e["evidence_ref"]]["quality"],
                }
                for e in evidence[-6:]
            ]
        worker.result["pending_source_reads"] = sources.pending()
        worker.result["evidence_audit"] = execution_audit(worker.task.evidence_request, calls)
        self.observations[run_id] = {
            "result": worker.result,
            "evidence": evidence,
            "tool_calls": calls,
            "pending_source_reads": sources.pending(),
        }

    def assign(self, agent_id, task, hypothesis="", expectation="", evidence_gap=""):
        worker = self.workers[agent_id]
        if not worker.future.done():
            raise ToolRejected("agent_busy", next_action="wait_agents")
        self._admit(
            worker.spec.tools,
            new=False,
            evidence_gap=evidence_gap,
            expert_id=worker.spec.expert_id,
            task=task,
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
