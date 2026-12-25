"""基线观测日志：记录实际编排，不生成奖励、不把并发控制流伪装成串行RL样本。"""

import hashlib
import json
import platform
import time
from collections import Counter
from copy import deepcopy
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from uuid import uuid4

from opspilot.harness.agent import AgentEvent

TRACE_VERSION = "baseline-trace-v1"
COST_FIELDS = (
    "model_request_events",
    "admitted_model_calls",
    "model_responses",
    "model_failures",
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "diagnostic_requests",
    "handler_attempts",
    "cache_hits",
    "control_requests",
)


def provenance(model, skills_dir):
    root = Path(__file__).resolve().parents[2]
    sources = sorted((root / "opspilot").rglob("*.py"))
    sources += [root / "scripts/export_baseline.py"]
    digest = hashlib.sha256()
    for path in sources:
        if path.is_file():
            digest.update(str(path.relative_to(root)).encode())
            digest.update(path.read_bytes())
    dependencies = {}
    for package in (
        "openai",
        "langchain",
        "langchain-core",
        "langchain-openai",
        "langgraph",
        "pydantic",
    ):
        try:
            dependencies[package] = version(package)
        except PackageNotFoundError:
            dependencies[package] = None
    # 显式白名单，绝不序列化Settings、客户端对象、API密钥或完整URL。
    settings = getattr(model, "provenance", {})
    allowed = (
        "model",
        "endpoint_host",
        "request_timeout",
        "sdk_retries",
        "max_output_tokens",
        "provider_revision",
    )
    settings = (
        {key: settings[key] for key in allowed if key in settings}
        if isinstance(settings, dict)
        else {}
    )
    return {
        "source_sha256": digest.hexdigest(),
        "python": platform.python_version(),
        "dependencies": dependencies,
        "model_settings": settings,
        "skill_digests": {
            str(path.relative_to(Path(skills_dir))): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(Path(skills_dir).glob("*/SKILL.md"))
        },
    }


class BaselineTrace:
    def __init__(self, store, metadata, public_task):
        self.store, self.metadata, self.public_task = store, metadata, public_task
        self.started = time.perf_counter()
        self.agent_name = (
            "master" if metadata["config"]["mode"] in {"dynamic", "feedback"} else "single"
        )
        self.root_run = metadata["episode_id"]
        self.master = None
        self.budget = None
        self.current = None
        self.decisions = self.closed = 0
        self.cost = Counter()
        self.usage_complete = True
        self.runs, self.requests, self.calls, self.pending_dispatches = {}, {}, {}, {}
        self.run_started_at = {}
        self._emit("baseline_episode_started", {"version": TRACE_VERSION, **metadata})

    def _emit(self, kind, data, run_id=None, step=0):
        actor = self.runs.get(run_id or self.root_run, {}).get("agent_name", self.agent_name)
        return self.store.append(
            AgentEvent(run_id or self.root_run, actor, kind, step, deepcopy(data))
        )

    def snapshot(self):
        return {
            **{key: self.cost[key] for key in COST_FIELDS},
            "admitted_model_calls": self.budget.model_calls if self.budget else None,
            "usage_complete": self.usage_complete and not self.requests,
            "pending_model_requests": len(self.requests),
            "elapsed_seconds": time.perf_counter() - self.started,
        }

    def _context(self):
        return {
            "state_version": TRACE_VERSION,
            "public_task": self.public_task,
            "observation": self.master.working_state() if self.master else {},
            "action_options": self.master.scheduling_options() if self.master else None,
        }

    def _close_decision(self, context, cost, boundary, next_input=None):
        if self.current is None:
            return
        start = self.current["cost_before"]
        self._emit(
            "baseline_decision_closed",
            {
                "decision_id": self.current["decision_id"],
                "next_state": context,
                "boundary": boundary,
                "next_model_input_event_id": next_input,
                "cost_after": cost,
                "cost_delta": {key: cost[key] - start[key] for key in COST_FIELDS},
                "elapsed_delta_seconds": cost["elapsed_seconds"] - start["elapsed_seconds"],
                "cost_scope": "all runs between boundaries; overlapping workers may finish in later intervals",
                "reward": None,
                "reward_version": None,
            },
            self.current["run_id"],
            self.current["step"],
        )
        self.current = None

    def _run(self, event):
        return self.runs.setdefault(
            event.run_id,
            {
                "run_id": event.run_id,
                "agent_name": event.agent_name,
                "expert_id": event.data.get("expert_id"),
                "metrics": Counter(),
                "phases": {},
                "state": "running",
                "decision_id": None,
                "dispatch_call": None,
            },
        )

    def _add(self, event, key, value=1, phase=None):
        self.cost[key] += value
        run = self._run(event)
        run["metrics"][key] += value
        if phase:
            run["phases"].setdefault(phase, Counter())[key] += value

    def handler_started(self, name, source):
        source = source or {}
        run_id = source.get("run_id")
        if run_id not in self.runs:
            return
        self.cost["handler_attempts"] += 1
        self.runs[run_id]["metrics"]["handler_attempts"] += 1
        self._emit(
            "baseline_handler_started",
            {"name": name, "call_id": source.get("call_id"), "worker_run_id": run_id},
            run_id,
        )

    def append(self, event):
        event_id = self.store.append(event)
        data, kind = event.data, event.kind
        run = self._run(event)
        if kind == "run_started":
            run["started_event_id"] = event_id
            self.run_started_at[event.run_id] = time.perf_counter()
            if event.agent_name == "master":
                self.root_run = event.run_id
            elif self.pending_dispatches.get(event.agent_name):
                parent = self.pending_dispatches[event.agent_name].pop(0)
                if not self.pending_dispatches[event.agent_name]:
                    del self.pending_dispatches[event.agent_name]
                run.update(decision_id=parent["decision_id"], dispatch_call=parent["call_key"])
                worker = (
                    self.master.scheduler.workers.get(event.agent_name) if self.master else None
                )
                run["attempt_id"] = worker.attempt_id if worker else None
                parent["worker_run_ids"].append(event.run_id)
                self._emit(
                    "baseline_task_linked",
                    {
                        "decision_id": parent["decision_id"],
                        "dispatch_call": parent["call_key"],
                        "worker_run_id": event.run_id,
                        "agent_id": event.agent_name,
                        "expert_id": run["expert_id"],
                        "attempt_id": run["attempt_id"],
                        "run_started_event_id": event_id,
                    },
                    event.run_id,
                )
        if kind == "llm_requested":
            if event.agent_name == "master":
                context, cost = self._context(), self.snapshot()
                self._close_decision(context, cost, "next_master_request", event_id)
                self.decisions += 1
                self.current = {
                    "decision_id": uuid4().hex,
                    "run_id": event.run_id,
                    "step": event.step,
                    "cost_before": cost,
                }
                self._emit(
                    "baseline_decision_started",
                    {
                        **self.current,
                        "index": self.decisions,
                        "state": context,
                        "model_input_event_id": event_id,
                        "available_control_tools": data.get(
                            "supplied_tool_names", data.get("available_tools", [])
                        ),
                        "decision_scope": "master_model_turn",
                        "behavior_policy": "llm",
                        "action_probability": None,
                        "action_log_prob": None,
                        "probability_source": "not_provided",
                        "exact_model_input_source": "llm_requested.messages; state snapshot may be larger than rendered context",
                    },
                    event.run_id,
                    event.step,
                )
            self._add(event, "model_request_events", phase=data.get("phase"))
            self.requests[(event.run_id, event.step)] = (time.perf_counter(), data.get("phase"))
        elif kind in {"llm_responded", "llm_failed"}:
            started, phase = self.requests.pop((event.run_id, event.step), (None, None))
            self._add(
                event,
                "model_responses" if kind == "llm_responded" else "model_failures",
                phase=phase,
            )
            usage = data.get("usage")
            if usage is None:
                self.usage_complete = False
            else:
                for key in ("input_tokens", "output_tokens", "total_tokens"):
                    self._add(event, key, usage[key], phase)
            if started is not None:
                self._emit(
                    "baseline_model_cost",
                    {
                        "response_event_id": event_id,
                        "phase": phase,
                        "expert_id": run["expert_id"],
                        "decision_id": self.current["decision_id"]
                        if event.agent_name == "master" and self.current
                        else run["decision_id"],
                        "latency_seconds": time.perf_counter() - started,
                        "usage": usage,
                        "usage_complete": usage is not None,
                        "error_category": data.get("error_category"),
                        "http_status": data.get("http_status"),
                    },
                    event.run_id,
                    event.step,
                )
        elif kind == "tool_requested":
            self._add(
                event, "control_requests" if event.agent_name == "master" else "diagnostic_requests"
            )
            if event.agent_name == "master" and self.current:
                try:
                    args = json.loads(data["arguments"])
                    args = args if isinstance(args, dict) else {}
                except (ValueError, TypeError):
                    args = {}
                expert_id = args.get("expert_id")
                if data["name"] == "assign_task" and self.master:
                    worker = self.master.scheduler.workers.get(args.get("agent_id"))
                    expert_id = worker.spec.expert_id if worker else None
                key = (event.run_id, event.step, data["call_id"])
                call = {
                    "decision_id": self.current["decision_id"],
                    "call_key": key,
                    "name": data["name"],
                    "expert_id": expert_id,
                    "projected_action": "STOP"
                    if data["name"] == "finish_diagnosis"
                    else expert_id
                    if data["name"] in {"spawn_agent", "assign_task"}
                    else None,
                    "request_event_id": event_id,
                    "worker_run_ids": [],
                }
                self.calls[key] = call
                if data["name"] in {"spawn_agent", "assign_task"}:
                    name = args.get("name", args.get("agent_id"))
                    if isinstance(name, str):
                        self.pending_dispatches.setdefault(name, []).append(call)
                self._emit("baseline_action_requested", call, event.run_id, event.step)
        elif kind == "tool_finished":
            result = data["result"]
            if event.agent_name != "master" and result.get("cache", {}).get("hit"):
                self._add(event, "cache_hits")
            key = (event.run_id, event.step, data["call_id"])
            if key in self.calls:
                call = self.calls[key]
                call.update(
                    accepted=bool(result.get("ok")),
                    result_event_id=event_id,
                    error=result.get("error"),
                )
                if not call["accepted"]:
                    self.pending_dispatches = {
                        k: [item for item in queue if item is not call]
                        for k, queue in self.pending_dispatches.items()
                        if any(item is not call for item in queue)
                    }
                if call["accepted"] and call["name"] in {"spawn_agent", "assign_task"}:
                    worker = self.master.scheduler.workers.get(result["data"]["agent_id"])
                    call["attempt_id"] = worker.attempt_id if worker else None
                self._emit("baseline_action_result", call, event.run_id, event.step)
        elif kind == "run_finished":
            request_key = (event.run_id, event.step)
            if data.get("error") == "model_budget_exhausted" and request_key in self.requests:
                self.requests.pop(request_key)
                self._emit(
                    "baseline_model_admission_rejected",
                    {"reason": "model_budget_exhausted"},
                    event.run_id,
                    event.step,
                )
            run.update(state=data["state"], error=data.get("error"), finished_event_id=event_id)
            if event.run_id in self.run_started_at:
                run["elapsed_seconds"] = time.perf_counter() - self.run_started_at[event.run_id]
        return event_id

    def finish(self, status, error, metrics):
        truncated = status in {"cancelled", "interrupted"} or error in {
            "diagnosis_timeout",
            "model_budget_exhausted",
            "tool_budget_exhausted",
            "agent_token_budget_reached",
            "max_steps_reached",
        }
        cost = self.snapshot()
        self._close_decision(self._context(), cost, "episode_end")
        result = {
            "version": TRACE_VERSION,
            "decisions": self.decisions,
            "terminated": not truncated,
            "truncated": truncated,
            "termination_reason": error or "report_submitted"
            if status == "completed"
            else error or status,
            "status": status,
            "state": status,
            "cost": cost,
            "session_metrics": metrics,
            "cost_reconciliation": {
                "admitted_model_calls": cost["admitted_model_calls"] == metrics["model_calls"],
                "unadmitted_request_events": cost["model_request_events"] - metrics["model_calls"],
                "known_tokens": cost["total_tokens"] == metrics["tokens"],
                "handler_attempts": cost["handler_attempts"]
                == metrics["diagnostic_executed_calls"],
                "cache_hits": cost["cache_hits"] == metrics["diagnostic_cache_hits"],
            },
            "runs": list(self.runs.values()),
            "reward": None,
            "reward_version": None,
            "training_transition_ready": False,
            "note": "orchestration turns may contain multiple actions and overlapping workers; not a six-action serial MDP",
        }
        self._emit("baseline_episode_finished", result)
        self.closed += 1
        return result
