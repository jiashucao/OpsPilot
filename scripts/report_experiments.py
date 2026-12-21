"""历史汇报实验的只读统计函数；旧混合实验的准备与续跑入口已退役。"""

import hashlib
import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path

METRICS = ("tokens", "model_calls", "tool_calls", "elapsed_seconds")


def known_cases():
    found = set()
    for p in sorted(Path("results").glob("*/sessions.sqlite3")):
        with closing(sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            for (payload,) in db.execute("SELECT payload FROM sessions"):
                case = json.loads(payload).get("config", {}).get("case_id")
                if case:
                    found.add(case)
    return found


def select_cases(pool, excluded, per_group, groups=None):
    strata = defaultdict(list)
    for case in pool:
        if case not in excluded:
            strata["/".join(case.split("/")[:2])].append(case)
    selected = []
    for key in sorted(groups or strata):
        candidates = sorted(
            strata[key], key=lambda c: hashlib.sha256(("report-20261215:" + c).encode()).hexdigest()
        )
        if len(candidates) < per_group:
            raise ValueError(f"Insufficient unused cases in {key}")
        selected.extend(candidates[:per_group])
    return selected


def comparisons(rows):
    output = {}
    for study, arms in (("feedback", ("off", "on")), ("skill", ("baseline", "candidate"))):
        group = [r for r in rows if r["study"] == study]
        aggregates = {}
        for arm in arms:
            selected = [r for r in group if r["arm"] == arm]
            n = len(selected)
            aggregates[arm] = {
                "n": n,
                "completed": sum(r["status"] == "completed" for r in selected),
                "usage_complete": all(r["metrics"].get("usage_complete", False) for r in selected),
                **{
                    k: sum(r["evaluation"][k] for r in selected) / n if n else None
                    for k in ("component_accuracy", "fault_type_accuracy", "joint_accuracy")
                },
                **{k: sum(r["metrics"].get(k, 0) for r in selected) for k in METRICS},
            }
        pairs = defaultdict(dict)
        for r in group:
            pairs[r["case_id"]][r["arm"]] = r
        matched = [p for p in pairs.values() if set(p) == set(arms)]
        wins = sum(p[arms[1]]["score"] > p[arms[0]]["score"] for p in matched)
        losses = sum(p[arms[1]]["score"] < p[arms[0]]["score"] for p in matched)
        valid = [
            p
            for p in matched
            if all(
                r["status"] == "completed"
                and r["metrics"].get("usage_complete", False)
                and (study != "skill" or r["skill_injection"]["matching_worker_count"] > 0)
                for r in p.values()
            )
        ]
        totals = {
            arm: {k: sum(p[arm]["metrics"].get(k, 0) for p in valid) for k in METRICS}
            for arm in arms
        }
        output[study] = {
            "arms": aggregates,
            "paired": len(matched),
            "wins": wins,
            "losses": losses,
            "complete_resource_pairs": len(valid),
            "complete_resource_totals": totals,
            "complete_resource_savings": {
                k: 1 - totals[arms[1]][k] / totals[arms[0]][k] if totals[arms[0]][k] else None
                for k in METRICS
            },
            "resource_subset_only": len(valid) != len(matched),
        }
    return output


def prepare(root):
    raise RuntimeError("Skill evolution has been removed; historical experiments cannot resume")


async def run(directory):
    raise RuntimeError("Skill evolution has been removed; historical experiments cannot resume")


if __name__ == "__main__":
    raise SystemExit("旧混合实验已退役；请只读查看历史结果，不启动或恢复此批次。")
