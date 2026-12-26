"""复核引用及执行覆盖；不替代Master判断因果，不读取标准答案。"""

import hashlib
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from opspilot.harness.source_reads import SourceReads
from opspilot.harness.tools import ToolRejected

REVIEW_VERSION = "evidence-review-v3"


class Citation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    evidence_ref: str = Field(min_length=1, max_length=200)
    quote: str = Field(
        default="",
        max_length=500,
        description="可省略，程序按evidence_ref附原文；无需手抄或复制JSON转义文本",
    )
    claim: str = Field(default="", max_length=400)
    kind: Literal["observation", "inference"] = "inference"


class CheckReview(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    check_index: int = Field(ge=0)
    status: Literal[
        "answered", "answered_alternative", "inconclusive", "unavailable", "not_performed"
    ] = Field(default="inconclusive", description="可省略；执行覆盖由程序核对，不必重复填写")
    evidence_refs: list[str] = Field(default_factory=list, max_length=8)
    reason: str = Field(min_length=1, max_length=500)


class UncertaintyResolution(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    uncertainty: str = Field(
        min_length=1,
        max_length=400,
        description="prior_uncertainty_ids中的短ID；兼容旧问题原文，不要求手抄长文本",
    )
    evidence_refs: list[str] = Field(min_length=1, max_length=8)
    reason: str = Field(min_length=1, max_length=400)


class EvidenceReview(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    citations: list[Citation] = Field(default_factory=list, max_length=12)
    checks: list[CheckReview] = Field(default_factory=list, max_length=4)
    candidate_comparison: str = Field(min_length=1, max_length=1200)
    gap_status: Literal["answered", "needs_followup", "unverifiable", "execution_blocked"]
    resolved_uncertainties: list[UncertaintyResolution] = Field(default_factory=list, max_length=8)
    remaining_uncertainties: list[Annotated[str, Field(min_length=1, max_length=400)]] = Field(
        default_factory=list, max_length=8
    )


def result_quality(result):
    if not result.get("ok"):
        return "failed"
    data = result.get("data")
    if data is None:
        return "unavailable"
    if not isinstance(data, str):
        if isinstance(data, dict) and (
            data.get("error") or data.get("isError") or data.get("ok") is False
        ):
            return "failed"
        return "available" if data else "empty_result"
    text = data.strip().lower()
    if (
        not text
        or "snapshot" in text
        and any(s in text for s in ("not recorded", "not available", "unavailable"))
    ):
        return "unavailable"
    if text in {"connection failed", "connection failed."}:
        return "ambiguous"
    if "unknown resource type" in text:
        return "unsupported"
    if "notfound" in text and "snapshot" not in text:
        return "object_absent"
    if text.startswith(("error:", "error from server", "an unexpected error")):
        return "failed"
    if text.startswith(("no error logs", "no resources found", "no active metric")):
        return "empty_result"
    return "available"


def collect_calls(run_id, events, registry=None):
    pending, calls = {}, []
    for event in events:
        data = event.data if hasattr(event, "data") else event["data"]
        kind = event.kind if hasattr(event, "kind") else event["kind"]
        step = event.step if hasattr(event, "step") else event["step"]
        key = (step, data.get("call_id"))
        if kind == "tool_requested":
            try:
                args = json.loads(data.get("arguments", "{}"))
                if not isinstance(args, dict):
                    args = {}
            except (ValueError, TypeError):
                args = {}
            if registry is not None and data["name"] in registry.names():
                tool = registry._tools[data["name"]]
                if tool.input_schema is None:
                    try:
                        args = tool.arguments.model_validate(args).model_dump(mode="json")
                    except ValueError:
                        args = {}
            pending[key] = (data["name"], args)
        elif kind == "tool_finished":
            name, args = pending.pop(key, (data.get("name"), {}))
            result = data["result"]
            value = result.get("data", result.get("error"))
            text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            cache = result.get("cache") or {}
            observation_id = (
                cache.get("observation_id")
                or hashlib.sha256(
                    json.dumps(
                        {"tool": name, "arguments": args, "data": value},
                        sort_keys=True,
                        ensure_ascii=False,
                    ).encode()
                ).hexdigest()
            )
            calls.append(
                {
                    "evidence_ref": f"{run_id}:{step}:{data.get('call_id')}",
                    "run_id": run_id,
                    "tool": name,
                    "arguments": args,
                    "quality": result_quality(result),
                    "text": text,
                    "observation_id": observation_id,
                    "cache_hit": bool(cache.get("hit")),
                    "new_observation": cache.get("new_observation"),
                }
            )
    for (step, call_id), (name, args) in pending.items():
        calls.append(
            {
                "evidence_ref": f"{run_id}:{step}:{call_id}",
                "run_id": run_id,
                "tool": name,
                "arguments": args,
                "quality": "unfinished",
                "text": "execution_status: tool_result_not_recorded",
                "observation_id": None,
                "cache_hit": False,
                "new_observation": None,
            }
        )
    return calls


def matches(check, call):
    return check["tool"] == call["tool"] and all(
        call["arguments"].get(k) == v for k, v in check.get("arguments", {}).items()
    )


def check_coverage(request, calls):
    """与执行端共用派生读取绑定；只记执行覆盖，不从文件名推断故障。"""
    checks = (request or {}).get("checks", [])
    reader = SourceReads(True, tuple(dict.fromkeys(c["tool"] for c in calls)))
    covered, result = set(), {i: [] for i in range(len(checks))}
    for call in calls:
        exact = {i for i, check in enumerate(checks) if matches(check, call)}
        deferred = reader.matching_deferred_check(checks, covered, call["tool"], call["arguments"])
        # 已知的精确计划优先，不让一条读取额外消耗一个待绑定检查。
        indices = exact or deferred
        for index in indices:
            result[index].append(call)
        if call["quality"] not in {"failed", "unfinished", "unsupported"}:
            covered.update(indices)
            reader.observe(
                call["tool"],
                call["arguments"],
                {"ok": True, "data": call["text"]},
                call["evidence_ref"],
            )
    return result


def source_limits(call):
    limits = []
    if call["tool"].removeprefix("mcp_") == "CheckServiceConnectivity":
        limits.append("仅连通性快照，不测RTT/丢包率/HTTP耗时，不能据此排除网络性能问题")
    if call["quality"] == "empty_result":
        limits.append("仅当前采样/过滤视图未检出，不代表故障窗口内不存在异常")
    if call["quality"] == "ambiguous":
        limits.append("失败原因不明确，也可能是快照缺项，不能直接判为DNS/拒绝连接/超时")
    if call["cache_hit"]:
        limits.append("缓存引用同一静态来源，不是新的独立时间样本")
    return limits


def execution_audit(request, calls):
    coverage = check_coverage(request, calls)
    return {
        "version": REVIEW_VERSION,
        "checks": [
            {
                "check_index": i,
                "matched_refs": [c["evidence_ref"] for c in coverage[i]],
            }
            for i, check in enumerate((request or {}).get("checks", []))
        ],
        "tool_evidence": [
            {
                k: c[k]
                for k in (
                    "evidence_ref",
                    "run_id",
                    "tool",
                    "arguments",
                    "quality",
                    "observation_id",
                    "cache_hit",
                    "new_observation",
                )
            }
            | {"excerpt": c["text"][:400], "source_limits": source_limits(c)}
            for c in calls
        ],
        "distinct_return_sources": len(
            {c["observation_id"] for c in calls if c["quality"] != "unfinished"}
        ),
        "note": "引用与执行覆盖可校验；来源数不代表独立证据，空结果/缓存/连通成功不自动证明候选。",
    }


def audit_view(audit):
    """工作状态仅展示有限原文索引；完整记录可按run_id定向读取。"""
    sources = audit.get("tool_evidence", [])
    selected = sources if len(sources) <= 8 else sources[:4] + sources[-4:]
    return {
        **audit,
        "checks": [
            {
                **c,
                "matched_refs": c["matched_refs"][:4],
                "matched_ref_count": len(c["matched_refs"]),
            }
            for c in audit.get("checks", [])
        ],
        "tool_evidence": [{k: v for k, v in c.items() if k != "arguments"} for c in selected],
        "omitted_source_count": len(sources) - len(selected),
        "read_hint": "原文索引不完整时read_observation按run_id和工具/关键词读取，未显示不等于未执行。",
    }


def uncertainties(value):
    return list(
        dict.fromkeys(
            (value or {}).get("remaining_uncertainties", [])
            + (value or {}).get("inherited_uncertainties", [])
        )
    )


def uncertainty_id(text):
    return "u_" + hashlib.sha256(text.encode()).hexdigest()[:12]


def review_decisions(history):
    decisions = []
    for item in history:
        for stage in ("evidence_review", "closure_review"):
            value = item.get(stage)
            if value:
                decisions.append(
                    {
                        "feedback_id": item["feedback_id"],
                        "run_id": item["observation"].get("run_id"),
                        "stage": stage,
                        "gap_status": value["gap_status"],
                        "citations": value["citations"],
                        "remaining_uncertainties": uncertainties(value),
                        "note": "引文已核对来源，claim仍是Master判断；inference不是工具观测，也不是正确性评分。",
                    }
                )
    return decisions


def validate_review(
    review,
    *,
    request,
    calls,
    all_calls,
    disposition,
    task_state,
    completion,
    prior_uncertainties=(),
):
    if review is None:
        raise ToolRejected(
            "evidence_review_required",
            next_action="按review_requirements引用实际原文、逐项核对检查和候选，再提交反馈",
        )
    lookup = {c["evidence_ref"]: c for c in all_calls}
    usable_quality = {"available", "empty_result", "object_absent"}
    warnings, cited, attached_citations = [], set(), []
    review = review.model_copy(deep=True)

    def attach(ref, citation=None):
        if ref not in lookup:
            warnings.append("unknown_evidence_reference_ignored")
            return False
        if ref in cited:
            return True
        call = lookup[ref]
        if (
            citation
            and citation.quote
            and " ".join(citation.quote.split()) not in " ".join(call["text"].split())
        ):
            raise ToolRejected(
                "evidence_quote_not_found",
                evidence_ref=ref,
                next_action="省略quote，程序直接附原文，无需重复read_observation",
            )
        citation = citation or Citation(evidence_ref=ref)
        cited.add(ref)
        attached_citations.append(
            {
                **citation.model_dump(),
                "quote": citation.quote or call["text"][:400],
                "quote_origin": "supplied" if citation.quote else "source_attached",
            }
        )
        return True

    for citation in review.citations:
        attach(citation.evidence_ref, citation)
    checks = (request or {}).get("checks", [])
    coverage = check_coverage(request, calls)
    supplied = {}
    for item in review.checks:
        if item.check_index >= len(checks) or item.check_index in supplied:
            warnings.append("review_check_index_ignored")
        else:
            supplied[item.check_index] = item
    normalized = []
    gaps = []
    for index, check in enumerate(checks):
        matched = coverage[index]
        usable = {c["evidence_ref"] for c in matched if c["quality"] in usable_quality}
        item = supplied.get(index)
        if item is None:
            refs = [c["evidence_ref"] for c in matched if c["evidence_ref"] in usable][:8]
            item = CheckReview(
                check_index=index,
                status="answered"
                if refs and review.gap_status == "answered"
                else "inconclusive"
                if matched
                else "not_performed",
                evidence_refs=refs,
                reason="程序派生执行覆盖；是否回答语义问题依据Master的gap_status，不是自动因果判定",
            )
        # 引用只能来自已有返回；显式逐项引用不必在citations中再抄一遍。
        refs = [r for r in item.evidence_refs if attach(r)]
        status = item.status
        if status == "answered" and not usable.intersection(refs):
            if usable:
                # Master判断该检查已回答，程序补上该检查实际返回的引用；不改候选判断。
                refs = [c["evidence_ref"] for c in matched if c["evidence_ref"] in usable][:8]
                for ref in refs:
                    attach(ref)
                warnings.append("check_execution_references_attached")
            else:
                status = "inconclusive" if matched else "not_performed"
                warnings.append("check_not_supported_by_execution")
        elif status == "answered_alternative" and not any(
            lookup[r]["quality"] in usable_quality for r in refs
        ):
            status = "inconclusive"
            warnings.append("alternative_evidence_required")
        elif status == "not_performed" and matched:
            status = "inconclusive"
            warnings.append("check_execution_status_mismatch")
        if status not in {"answered", "answered_alternative"}:
            if (request or {}).get("execution_policy") == "goal":
                warnings.append("suggested_check_not_performed")
            else:
                gaps.append(f"检查{index}尚未回答：{check.get('target') or check['tool']}"[:400])
        normalized.append(item.model_copy(update={"status": status, "evidence_refs": refs}))
    review.checks = normalized
    if review.gap_status == "answered" and (
        gaps
        or not cited
        or not any(lookup[r]["quality"] in usable_quality for r in cited)
        or task_state != "completed"
        or completion in {"partial", "blocked"}
        or "unknown_evidence_reference_ignored" in warnings
        or "review_check_index_ignored" in warnings
    ):
        review.gap_status = "needs_followup"
        warnings.append("gap_downgraded_to_needs_followup")
        if not gaps:
            gaps.append("有效引用或任务完成状态不足，保留缺口，不能认定证据足够")
    review.remaining_uncertainties = list(dict.fromkeys(review.remaining_uncertainties + gaps))
    # 自动生成的检查缺口也必须保留；不按原模型列表长度丢弃。
    expected = {
        "answered": "evidence_sufficient",
        "needs_followup": "followup",
        "unverifiable": "unverifiable",
        "execution_blocked": "execution_blocked",
    }[review.gap_status]
    if disposition is not None and disposition != expected:
        warnings.append("review_disposition_normalized")
        if disposition == "followup" and expected == "evidence_sufficient":
            expected = "followup"
            review.gap_status = "needs_followup"
            review.remaining_uncertainties.append("Master显式要求补查，保留缺口，不自动关闭")
    resolved = set()
    by_id = {uncertainty_id(text): text for text in prior_uncertainties}
    for item in review.resolved_uncertainties:
        text = by_id.get(item.uncertainty, item.uncertainty)
        if text not in prior_uncertainties:
            warnings.append("unrecognized_uncertainty_kept_unresolved")
            continue  # 不能误清除问题，也不因写法不匹配卡死整次反馈。
        if not set(item.evidence_refs).issubset(cited) or not any(
            lookup[r]["quality"] in {"available", "empty_result", "object_absent"}
            for r in item.evidence_refs
        ):
            warnings.append("uncertainty_resolution_requires_evidence")
            continue
        resolved.add(text)
    # 引文对应真实返回不等于因果成立；该边界在状态与持久化结果中明确保留。
    return {
        **review.model_dump(),
        "citations": attached_citations,
        "warnings": list(dict.fromkeys(warnings)),
        "inherited_uncertainties": [
            u
            for u in prior_uncertainties
            if u not in resolved and u not in review.remaining_uncertainties
        ],
    }, expected


def report_limits(history):
    return [
        {
            "feedback_id": f["feedback_id"],
            "run_id": f["observation"].get("run_id"),
            "disposition": f["disposition"],
            "reason": f.get("closure_reason"),
            "missing_evidence": (f.get("evidence_request") or {}).get("missing_evidence"),
            "hypothesis": f.get("hypothesis"),
            "remaining_uncertainties": uncertainties(
                f.get("closure_review") or f.get("evidence_review")
            ),
        }
        for f in history
        if not f.get("next_feedback_id")
        and (
            f.get("disposition") in {"unverifiable", "execution_blocked"}
            or uncertainties(f.get("closure_review") or f.get("evidence_review"))
        )
    ]
