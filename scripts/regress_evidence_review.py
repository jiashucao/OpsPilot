"""对既有工具返回做只读复核结构回归；不补造历史反馈，不重诊断/重评分。"""

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from opspilot.feedback.review import EvidenceReview, collect_calls, execution_audit, validate_review
from opspilot.harness.tools import ToolRejected
from scripts.regress_evidence_routing import connect


def regress(paths):
    before = {str(p.resolve()): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    rows, totals = [], Counter()
    for path in paths:
        with closing(connect(path)) as connection:
            for sid, raw in connection.execute("SELECT id,payload FROM sessions ORDER BY created"):
                session = json.loads(raw)
                grouped = defaultdict(list)
                for run, kind, step, data in connection.execute(
                    """SELECT run_id,kind,step,data FROM agent_events
                    WHERE json_extract(data,'$.session_id')=? AND agent_name!='master'
                    AND kind IN ('tool_requested','tool_finished') ORDER BY id""",
                    (sid,),
                ):
                    grouped[run].append({"kind": kind, "step": step, "data": json.loads(data)})
                calls = [c for run, events in grouped.items() for c in collect_calls(run, events)]
                qualities = Counter(c["quality"] for c in calls)
                totals.update(qualities)
                source = next(
                    (
                        c
                        for c in calls
                        if c["quality"] in {"available", "empty_result", "object_absent"}
                        and c["text"].strip()
                    ),
                    None,
                )
                probe = None
                if source:
                    # 这里只验证引文原样可查，needs_followup不宣称历史调查已经回答了缺口。
                    base = {
                        "citations": [
                            {
                                "evidence_ref": source["evidence_ref"],
                                "quote": source["text"][:120],
                                "claim": "离线程序仅核对返回原文存在，不推断故障原因",
                                "kind": "observation",
                            }
                        ],
                        "checks": [],
                        "candidate_comparison": "回归探针不是历史模型反馈，也不判断候选真伪",
                        "gap_status": "needs_followup",
                        "remaining_uncertainties": ["未执行新的语义诊断"],
                    }
                    validate_review(
                        EvidenceReview.model_validate(base),
                        request=None,
                        calls=calls,
                        all_calls=calls,
                        disposition="followup",
                        task_state=session.get("status", "completed"),
                        completion=None,
                    )
                    bad = json.loads(json.dumps(base))
                    bad["citations"][0]["quote"] = (
                        "__NOT_OBSERVED_" + hashlib.sha256(source["text"].encode()).hexdigest()
                    )
                    assert bad["citations"][0]["quote"] not in source["text"]
                    try:
                        validate_review(
                            EvidenceReview.model_validate(bad),
                            request=None,
                            calls=calls,
                            all_calls=calls,
                            disposition="followup",
                            task_state="completed",
                            completion=None,
                        )
                    except ToolRejected as exc:
                        assert exc.code == "evidence_quote_not_found"
                    else:
                        raise AssertionError("Fabricated quotation accepted")
                    bad["citations"][0].update(evidence_ref="foreign-session", quote="anything")
                    try:
                        validate_review(
                            EvidenceReview.model_validate(bad),
                            request=None,
                            calls=calls,
                            all_calls=calls,
                            disposition="followup",
                            task_state="completed",
                            completion=None,
                        )
                    except ToolRejected as exc:
                        assert exc.code == "unknown_evidence_reference"
                    else:
                        raise AssertionError("Foreign reference accepted")
                    probe = {
                        "kind": "program_authored_reference_check_not_historical_review",
                        "reference": source["evidence_ref"],
                        "original_quote_found": True,
                        "forged_quote_rejected": True,
                        "foreign_reference_rejected": True,
                    }
                audit = execution_audit(None, calls)
                rows.append(
                    {
                        "database": str(path),
                        "session_id": sid,
                        "case_id": session["config"]["case_id"],
                        "tool_records": len(calls),
                        "qualities": dict(qualities),
                        "cache_hits": sum(c["cache_hit"] for c in calls),
                        "distinct_return_sources": audit["distinct_return_sources"],
                        "legacy_feedback_without_structured_review": sum(
                            not f.get("evidence_review") for f in session.get("feedback", [])
                        ),
                        "source_limit_examples": [
                            {
                                "reference": c["evidence_ref"],
                                "tool": c["tool"],
                                "quality": c["quality"],
                                "limits": c["source_limits"],
                            }
                            for c in audit["tool_evidence"]
                            if c["source_limits"]
                        ][:4],
                        "quote_probe": probe,
                    }
                )
    after = {str(p.resolve()): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    if before != after:
        raise RuntimeError("Source database changed during regression")
    return {
        "scope": "Evidence integrity/metadata regression, not causal or diagnosis validation. Legacy feedback is not rewritten. No model or diagnostic handler execution.",
        "sessions_checked": len(rows),
        "qualities": dict(totals),
        "quote_probes": sum(r["quote_probe"] is not None for r in rows),
        "legacy_feedback_without_structured_review": sum(
            r["legacy_feedback_without_structured_review"] for r in rows
        ),
        "sources_unchanged": True,
        "hashes_before": before,
        "hashes_after": after,
        "rows": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, action="append", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError("Refusing to overwrite regression output")
    result = regress(args.database)
    with args.output.open("x") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(
        json.dumps(
            {
                k: result[k]
                for k in (
                    "sessions_checked",
                    "quote_probes",
                    "legacy_feedback_without_structured_review",
                    "sources_unchanged",
                )
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
