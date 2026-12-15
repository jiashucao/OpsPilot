"""预先固定12例的成对检验；不因中间结果改变样本或验收阈值。"""

import asyncio
import itertools
import json
import math
from pathlib import Path

from scripts.check_feedback_effect import experiment, save


def signflip_p(differences):
    """单侧精确配对符号置换检验：负值表示开启组更省。"""
    observed = sum(differences)
    return sum(
        sum(s * d for s, d in zip(signs, differences, strict=True)) <= observed + 1e-12
        for signs in itertools.product((-1, 1), repeat=len(differences))
    ) / 2 ** len(differences)


def analyze(rows, planned):
    pairs = {}
    for row in rows:
        pairs.setdefault(row["case_id"], {})[row["mode"]] = row
    complete = len(pairs) == planned and all(
        set(p) == {"dynamic", "feedback"} for p in pairs.values()
    )
    if not complete:
        return {"complete": False, "accepted": False}
    wins = losses = 0
    differences = []
    quality_guard = True
    for pair in pairs.values():
        off, on = pair["dynamic"], pair["feedback"]
        wins += on["final_score"]["joint"] > off["final_score"]["joint"]
        losses += on["final_score"]["joint"] < off["final_score"]["joint"]
        quality_guard &= all(
            r["status"] == "completed"
            and r["metrics"]["usage_complete"]
            and r["metrics"]["tokens"] > 0
            for r in (off, on)
        )
        differences.append(
            math.log(max(1, on["metrics"]["tokens"]) / max(1, off["metrics"]["tokens"]))
        )
    discordant = wins + losses
    accuracy_p = sum(math.comb(discordant, k) for k in range(wins, discordant + 1)) / 2**discordant
    resource_p = signflip_p(differences)
    total = {
        m: sum(r["metrics"]["tokens"] for r in rows if r["mode"] == m)
        for m in ("dynamic", "feedback")
    }
    return {
        "complete": True,
        "paired_accuracy_wins": wins,
        "paired_accuracy_losses": losses,
        "accuracy_one_sided_p": accuracy_p,
        "token_one_sided_p": resource_p,
        "total_tokens": total,
        "all_completed_with_full_usage": quality_guard,
        "accuracy_pass": wins > losses and accuracy_p < 0.025,
        "resource_pass": quality_guard
        and wins >= losses
        and total["feedback"] < total["dynamic"]
        and resource_p < 0.025,
        "accepted": (wins > losses and accuracy_p < 0.025)
        or (
            quality_guard
            and wins >= losses
            and total["feedback"] < total["dynamic"]
            and resource_p < 0.025
        ),
        "limits": "Accumulation pilot, one repetition/case; quality guard is observed non-degradation, not a powered statistical non-inferiority test. Independent confirmation needed.",
    }


async def main():
    previous = json.loads(Path("results/dynamic-baseline30-20261214-v1/plan.json").read_text())
    cases = [r["case_id"] for r in previous["cases"][2:14]]
    protocol = {
        "selection": "Frozen baseline list positions 3..14; exclude two already examined feedback pilot cases; no selection by gold/performance",
        "cases": cases,
        "planned_runs": 24,
        "primary": [
            "exact joint accuracy",
            "total tokens with all reports complete/full usage and observed joint accuracy not lower",
        ],
        "tests": "Exact one-sided McNemar for accuracy; exact paired sign-flip on log token ratios for resources",
        "threshold_each": 0.025,
        "multiplicity": "Bonferroni for two primary hypotheses",
        "no_optional_stopping": True,
        "no_replacement_or_automatic_retries": True,
        "latency_and_calls": "Descriptive only; not alternative acceptance metrics after looking at outcomes",
        "scope": "accumulation pilot; no final-test/evolution data; no statistical non-inferiority claim",
    }
    directory = await experiment("/Users/jiashucao/code/Cloud-OpsBench", cases, protocol)
    result = json.loads((directory / "summary.json").read_text())
    verdict = analyze(result["runs"], len(cases))
    save(directory / "VERDICT.json", verdict)
    print("VERDICT " + str(directory) + " " + json.dumps(verdict), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
