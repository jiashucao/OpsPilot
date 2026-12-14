from copy import deepcopy

from scripts.audit_harness import audit_events


def event(run, agent, kind, step, data):
    return {"run_id": run, "agent_name": agent, "kind": kind, "step": step, "data": data}


def call(run, agent, step, name, result):
    return [
        event(run, agent, "llm_requested", step, {}),
        event(
            run,
            agent,
            "llm_responded",
            step,
            {
                "message": {
                    "tool_calls": [{"type": "function", "id": "c", "function": {"name": name}}]
                }
            },
        ),
        event(run, agent, "tool_requested", step, {"call_id": "c", "name": name}),
        event(run, agent, "tool_finished", step, {"call_id": "c", "name": name, "result": result}),
    ]


def trace():
    return (
        call("m", "master", 1, "spawn_agent", {"ok": True, "data": {}})
        + [event("r", "worker", "run_started", 0, {})]
        + call(
            "r",
            "worker",
            1,
            "observe",
            {"ok": True, "cache": {"observation_id": "a", "hit": False}},
        )
        + call(
            "r", "worker", 2, "observe", {"ok": True, "cache": {"observation_id": "a", "hit": True}}
        )
    )


def test_model_declared_repeat_and_cache_hit_are_not_harness_faults():
    result = audit_events(trace())
    assert not any(result["findings"].values())
    assert result["counts"]["cache_hits"] == 1
    assert result["model_requests"] == 3


def test_unrequested_execution_and_reexecuted_static_cache_are_detected():
    events = trace()
    duplicate = deepcopy(events[-2:])
    duplicate[-1]["data"]["result"]["cache"]["hit"] = False
    result = audit_events(events + duplicate)
    assert result["findings"]["extra_tool_requests"] == 1
    assert result["findings"]["reexecuted_successful_cache_ids"] == 1
