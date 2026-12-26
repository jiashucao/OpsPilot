"""模型工作视图：关键事实保留一份正文，其余位置使用run/证据引用。原始状态不改写。"""

from copy import deepcopy

from opspilot.feedback.review import uncertainty_id


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


def project_state(state):
    result = deepcopy(state)
    ledger = result.setdefault("decision_evidence", [])
    for agent in result.get("agents", []):
        receipt = agent.pop("task_response", None)
        if receipt:
            if not any(item.get("run_id") == agent.get("run_id") for item in ledger):
                ledger.append(
                    {
                        "run_id": agent.get("run_id"),
                        "source_kind": "recorded_receipt_view",
                        "receipt": receipt,
                    }
                )
            agent["receipt_ref"] = agent.get("run_id")
            agent["task_completion"] = receipt.get("task_completion")
        agent.pop("tools", None)  # 权限已在expert_pool列出。
        if any(
            item.get("run_id") == agent.get("run_id")
            and item.get("source_kind") == "partial_tool_evidence"
            for item in ledger
        ):
            agent.pop("partial_evidence", None)
            agent.pop("pending_source_reads", None)
            agent["partial_evidence_ref"] = agent.get("run_id")
    # 引用已验证的原文只存一份；重复出现在回执中的引文不再复制。
    known_quotes = "\n".join(strings(ledger))
    seen = set()
    for review in result.get("review_decisions", []):
        for citation in review.get("citations", []):
            quote = citation.pop("quote", None)
            if (
                quote
                and quote not in known_quotes
                and (citation.get("evidence_ref"), quote) not in seen
            ):
                ledger.append(
                    {
                        "source_kind": "review_quote",
                        "evidence_ref": citation.get("evidence_ref"),
                        "quote": quote,
                    }
                )
                seen.add((citation.get("evidence_ref"), quote))
            citation["quote_location"] = "decision_evidence"
    for requirement in result.get("review_requirements", []):
        prior = requirement.pop("prior_uncertainties", [])
        if prior:
            requirement["prior_uncertainty_ids"] = [
                {"uncertainty_id": uncertainty_id(u), "text": u} for u in prior
            ]
        request = requirement.pop("request", None)
        if request:
            # 活跃计划在evidence_requests中已有完整正文；离线旧视图可能缺台账。
            plans = result.setdefault("evidence_requests", [])
            if not any(p.get("request") == request for p in plans):
                plans.append({"agent_id": requirement.get("agent_id"), "request": request})
            requirement["request_location"] = "evidence_requests"
        for source in requirement.get("audit", {}).get("tool_evidence", []):
            source.pop("excerpt", None)
            source.pop("arguments", None)
    for evidence in result.get("evidence", []):
        evidence.pop("observation_excerpt", None)
        evidence.pop("note", None)
    reads = result.get("observation_reads", [])
    result["observation_read_count"] = max(result.get("observation_read_count", 0), len(reads))
    result["observation_reads"] = [
        {k: v for k, v in item.items() if k != "excerpt"} for item in reads[-4:]
    ]
    for feedback in result.get("feedback", []):
        feedback.pop("reflection", None)
    result["context_view_version"] = "single-copy-state-v1"
    return result
