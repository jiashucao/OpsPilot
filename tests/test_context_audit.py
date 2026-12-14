from scripts.context_audit import audit_events


def event(kind, step, data, run="r", agent="worker"):
    return {"kind": kind, "step": step, "data": data, "run_id": run, "agent_name": agent}


def test_repeated_messages_count_within_run_and_usage_stays_actual():
    messages = [
        {"role": "system", "content": "private prompt"},
        {"role": "user", "content": "task"},
    ]
    events = [
        event("llm_requested", 1, {"messages": messages}),
        event("llm_responded", 1, {"usage": {"input_tokens": 50, "output_tokens": 5}}),
        event("llm_requested", 2, {"messages": messages}),
        event("llm_requested", 1, {"messages": messages}, run="other"),
    ]
    result = audit_events(events)
    first, second, other = result["requests"]
    assert first["repeated_message_chars"] == 0
    assert second["repeated_message_chars"] == first["message_chars"]
    assert sum(second["repeated_chars_by_category"].values()) == second["message_chars"]
    assert other["repeated_message_chars"] == 0
    assert second["usage"] is None
    assert result["agents"]["worker"]["input_tokens"] == 50
    assert result["agents"]["worker"]["responses_with_usage"] == 1
    assert "private prompt" not in str(result)


def test_exact_observation_reuse_errors_and_reporting_are_separate():
    events = []
    for step, run, agent, arguments, result in [
        (1, "a", "worker", '{"x": 1}', {"ok": True, "data": "same"}),
        (2, "a", "worker", '{"x":1}', {"ok": True, "data": "same"}),
        (3, "a", "worker", '{"x":1}', {"ok": False, "error": "tool_not_allowed"}),
        (1, "m", "master", "{}", {"ok": True, "data": {"accepted": True}}),
    ]:
        name = "finish_diagnosis" if agent == "master" else "inspect"
        for kind, data in [
            ("llm_requested", {"messages": []}),
            ("tool_requested", {"call_id": str(step), "name": name, "arguments": arguments}),
            ("tool_finished", {"call_id": str(step), "result": result}),
        ]:
            events.append(event(kind, step, data, run, agent))
    result = audit_events(events)
    a, b, c, report = result["requests"]
    assert a["new_exact_environment_observations"] == 1
    assert b["repeated_environment_observations"] == 1
    assert c["tool_errors"] == {"tool_not_allowed": 1}
    assert report["new_exact_environment_observations"] == 0
    assert report["control_calls"] == {"finish_diagnosis": 1}
    assert "No new observation does not mean useless" in result["method"]["limitations"]
