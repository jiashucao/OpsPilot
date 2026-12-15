"""从执行事件统计协议失败、重复读取及学习成本，不重跑任何模型。"""

import argparse
import csv
import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path


def audit(directory):
    directory = Path(directory)
    result = json.loads((directory / "RESULT.json").read_text())
    items = []
    with closing(sqlite3.connect(directory / "sessions.sqlite3")) as db:
        for run in result["runs"]:
            sid = run["session_id"]
            events = [
                (k, a, json.loads(d))
                for k, a, d in db.execute(
                    "SELECT kind,agent_name,data FROM agent_events WHERE json_extract(data,'$.session_id')=? ORDER BY id",
                    (sid,),
                )
            ]
            failures = Counter(
                d["result"].get("error")
                for k, _, d in events
                if k == "tool_finished" and not d["result"].get("ok")
            )
            calls = Counter(
                d["name"] for k, a, d in events if k == "tool_requested" and a == "master"
            )
            row = {k: run[k] for k in ("study", "case_id", "arm", "session_id", "status", "score")}
            row.update(
                {
                    k: run["metrics"].get(k)
                    for k in (
                        "agents_created",
                        "peak_concurrency",
                        "diagnostic_executed_calls",
                        "diagnostic_cache_hits",
                        "usage_complete",
                    )
                }
            )
            row.update(
                context_compactions=sum(k == "context_compacted" for k, _, _ in events),
                master_read_observation=calls["read_observation"],
                observation_already_read=failures["observation_already_read"],
                invalid_arguments=failures["invalid_arguments"],
                generic_tool_execution_failed=failures["tool_execution_failed"],
                llm_failed=sum(k == "llm_failed" for k, _, _ in events),
                feedback_count=run["feedback_effect"]["feedback_count"],
                feedback_contradicted=run["feedback_effect"]["contradicted"],
                feedback_followups=run["feedback_effect"]["followups_reviewed"],
                skill_injected_workers=run["skill_injection"]["matching_worker_count"],
                master_model_calls=sum(
                    k == "llm_requested" and a == "master" for k, a, _ in events
                ),
                worker_model_calls=sum(
                    k == "llm_requested" and a != "master" for k, a, _ in events
                ),
                master_known_tokens=sum(
                    (d.get("usage") or {}).get("total_tokens", 0)
                    for k, a, d in events
                    if k == "llm_responded" and a == "master"
                ),
                worker_known_tokens=sum(
                    (d.get("usage") or {}).get("total_tokens", 0)
                    for k, a, d in events
                    if k == "llm_responded" and a != "master"
                ),
            )
            row["usage_sum_matches_budget"] = (
                row["master_known_tokens"] + row["worker_known_tokens"] == run["metrics"]["tokens"]
            )
            items.append(row)
    totals = defaultdict(Counter)
    for row in items:
        for key in (
            "context_compactions",
            "master_read_observation",
            "observation_already_read",
            "invalid_arguments",
            "generic_tool_execution_failed",
            "llm_failed",
            "feedback_count",
            "feedback_contradicted",
            "feedback_followups",
            "master_model_calls",
            "worker_model_calls",
            "master_known_tokens",
            "worker_known_tokens",
        ):
            totals[row["study"] + "/" + row["arm"]][key] += row[key]
    old = json.loads(Path("results/skill-verified-20261215T045756244376Z/RESULT.json").read_text())
    unique = {r["id"]: r for r in old["learning_sessions"]}
    learning = {
        "sessions": list(unique),
        "known_totals": {
            k: sum(r["metrics"].get(k, 0) for r in unique.values())
            for k in ("tokens", "model_calls", "tool_calls", "elapsed_seconds")
        },
        "usage_complete": all(r["metrics"].get("usage_complete", False) for r in unique.values()),
        "new_learning_calls_in_this_batch": 0,
        "note": "本批只验证已冻结的同一V1；上述一次性学习开销来自原3次复核+1次候选生成，不能混入本批诊断或视作免费。",
    }
    payload = {
        "status": result["status"],
        "rows": items,
        "totals": dict(totals),
        "learning_cost": learning,
        "known_new_diagnosis_tokens": sum(r["metrics"]["tokens"] for r in result["runs"]),
        "all_usage_complete": all(
            r["metrics"].get("usage_complete", False) for r in result["runs"]
        ),
    }
    (directory / "AUDIT.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2))
    if items:
        with (directory / "AUDIT.csv").open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(items[0]))
            writer.writeheader()
            writer.writerows(items)
    print(json.dumps({"totals": dict(totals), "learning_cost": learning}, ensure_ascii=False))
    return payload


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    audit(parser.parse_args().directory)
