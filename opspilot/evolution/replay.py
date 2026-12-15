"""可信回放门禁：独立验证及确认，质量不退步时允许以请求数减少激活。"""

import json
import math


def replay_gate(pairs, min_saving=0.05):
    if not pairs or len({p["case_id"] for p in pairs}) != len(pairs):
        raise ValueError("Distinct replay cases required")
    for p in pairs:
        for arm in ("baseline", "candidate"):
            r = p[arm]
            if r["status"] != "completed":
                return {"accepted": False, "reason": "incomplete_report"}
            if not math.isfinite(r["score"]) or not 0 <= r["score"] <= 1:
                raise ValueError("Invalid score")
            if not isinstance(r["model_calls"], int) or r["model_calls"] <= 0:
                raise ValueError("Invalid request count")
    quality_safe = all(p["candidate"]["score"] >= p["baseline"]["score"] for p in pairs)
    accuracy_gain = sum(p["candidate"]["score"] for p in pairs) > sum(
        p["baseline"]["score"] for p in pairs
    )
    off = sum(p["baseline"]["model_calls"] for p in pairs)
    on = sum(p["candidate"]["model_calls"] for p in pairs)
    saving = 1 - on / off
    return {
        "accepted": quality_safe and (accuracy_gain or saving >= min_saving),
        "quality_non_regression": quality_safe,
        "accuracy_gain": accuracy_gain,
        "request_saving_fraction": saving,
        "baseline_requests": off,
        "candidate_requests": on,
    }


def transfer_gate(pairs, target_families):
    gate = replay_gate(pairs)
    if gate.get("reason") == "incomplete_report":
        return {**gate, "newly_detected_cases": [], "regressed_cases": []}
    recovered = [
        p["case_id"]
        for p in pairs
        if p["baseline"].get("score") == 0
        and p["candidate"].get("score") == 1
        and p["baseline"].get("problem_family") in target_families
        and p["candidate"].get("problem_family") == p["baseline"].get("problem_family")
    ]
    regressed = [p["case_id"] for p in pairs if p["candidate"]["score"] < p["baseline"]["score"]]
    gate.update(
        newly_detected_cases=recovered, regressed_cases=regressed, resource_gain_is_secondary=True
    )
    gate["accepted"] = bool(gate.get("quality_non_regression") and recovered)
    if not recovered:
        gate["transfer_reason"] = (
            "No verified old-missed/new-found case in the learned problem families"
        )
    return gate


async def validate_candidate(engine, version, splits, evaluate, *, confirmation_ids):
    """evaluate(case, markdown)返回真实回放记录；验证/确认均不能用于候选生成。"""
    service = engine.service
    row = service.skills.get(version)
    provenance = json.loads(row["provenance"])
    source_cases = []
    source_records = []
    for sid in provenance.get("sessions", []):
        r = service.sessions.get(sid)
        splits.require(r["config"]["case_id"], "accumulation")
        source_cases.append(r["config"]["case_id"])
        source_records.append(r)
    if (
        not source_cases
        or len(set(confirmation_ids)) != len(confirmation_ids)
        or not confirmation_ids
        or not set(confirmation_ids) < set(splits.validation)
    ):
        raise ValueError("Accumulation provenance and separate validation/confirmation required")
    if provenance.get("objective") == "missed_issue_transfer":
        from opspilot.evolution.learning import eligible_misses

        trusted = eligible_misses(service, source_records)
        signals = provenance.get("missed_issues", [])
        if not signals or any(trusted.get(s.get("id")) != s for s in signals):
            raise ValueError("Candidate requires the original confirmed missed-issue records")
    service.sessions.bind_splits(splits.model_dump())
    active = next((r for r in service.skills.active() if r["name"] == row["name"]), None)
    from opspilot.evolution.skills import SkillLoader

    loader = SkillLoader(service.skills_dir, service.skills)
    old = loader.load(row["name"]) if row["name"] in {m["name"] for m in loader.catalog()} else None
    from opspilot.evolution.patches import require_current_base

    require_current_base(provenance, old)
    pairs = []
    for i, case in enumerate(splits.validation):
        values = {}
        for arm in ("baseline", "candidate") if i % 2 == 0 else ("candidate", "baseline"):
            values[arm] = await evaluate(case, old if arm == "baseline" else row["markdown"])
        pairs.append({"case_id": case, **values})
    discovery = [p for p in pairs if p["case_id"] not in confirmation_ids]
    confirmation = [p for p in pairs if p["case_id"] in confirmation_ids]
    if provenance.get("objective") == "missed_issue_transfer":
        families = {item["problem_family"] for item in provenance.get("missed_issues", [])}
        gate, confirm = transfer_gate(discovery, families), transfer_gate(confirmation, families)
    elif provenance.get("update_mode") == "missed_issue_patch_v2":
        gate, confirm = replay_gate(discovery), replay_gate(confirmation)
        for result in (gate, confirm):
            result["accepted"] = bool(
                result.get("quality_non_regression") and result.get("accuracy_gain")
            )
    else:
        gate, confirm = replay_gate(discovery), replay_gate(confirmation)
    # 与EvoAgent一样保留独立确认：正确性不得退化，两部分均应显示收益。
    accepted = gate["accepted"] and confirm["accepted"]
    refreshed = SkillLoader(service.skills_dir, service.skills)
    require_current_base(
        provenance,
        refreshed.load(row["name"])
        if row["name"] in {m["name"] for m in refreshed.catalog()}
        else None,
    )
    service.skills.decide_replay(
        version,
        baseline_version=active["id"] if active else None,
        accepted=accepted,
        evaluation={
            "validation": gate,
            "confirmation": confirm,
            "pairs": pairs,
            "baseline_markdown": old,
        },
    )
    return {"accepted": accepted, "validation": gate, "confirmation": confirm, "pairs": pairs}
