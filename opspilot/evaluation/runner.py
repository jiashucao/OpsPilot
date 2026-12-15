import json
from pathlib import Path

from opspilot.environments.cloudops import CloudOpsEnvironment
from opspilot.evaluation.cloudops import CloudOpsEvaluator
from opspilot.evaluation.splits import DatasetSplits
from opspilot.evolution.engine import EvolutionEngine
from opspilot.orchestration.service import RunConfig


async def case_run(service, model, root, case_id, mode, split, override=None):
    evaluator = CloudOpsEvaluator(root)
    environment = CloudOpsEnvironment(root, case_id, evaluator.query(case_id))
    run = await service.run(
        model,
        environment,
        RunConfig(mode=mode, case_id=case_id, split=split),
        skill_overrides=[override] if override else None,
    )
    evaluation = evaluator.evaluate(
        case_id, run.get("report"), service.events.session_events(run["id"])
    )
    service.sessions.put(run["id"], run["status"], {**run, "evaluation": evaluation})
    return {
        "session_id": run["id"],
        "mode": mode,
        "case_id": case_id,
        "status": run["status"],
        "evaluation": evaluation,
        "metrics": run["metrics"],
    }


async def benchmark(args, service, model):
    splits = DatasetSplits.model_validate_json(Path(args.splits).read_text())
    service.sessions.bind_splits(splits.model_dump())
    cases = getattr(splits, args.split)
    if not cases:
        raise ValueError("Empty experiment split")
    rows = []
    for case in cases:
        for mode in args.modes:
            rows.append(await case_run(service, model, args.benchmark_root, case, mode, args.split))
    summary = {}
    for mode in args.modes:
        group = [row for row in rows if row["mode"] == mode]
        summary[mode] = {
            key: sum(row["evaluation"][key] for row in group) / len(group)
            for key in ["component_accuracy", "fault_type_accuracy", "joint_accuracy"]
        }
        summary[mode]["milestone_coverage"] = sum(
            row["evaluation"]["process"]["milestone_coverage_score"] for row in group
        ) / len(group)
        summary[mode]["mean_metrics"] = {
            key: sum(row["metrics"][key] for row in group) / len(group)
            for key in [
                "tokens",
                "model_calls",
                "tool_calls",
                "elapsed_seconds",
                "agents_created",
                "peak_concurrency",
            ]
        }
    return {"split": args.split, "runs": rows, "summary": summary}


async def validate_skill(args, service, model):
    splits = DatasetSplits.model_validate_json(Path(args.splits).read_text())
    service.sessions.bind_splits(splits.model_dump())

    version = service.skills.get(args.version)
    if json.loads(version["provenance"]).get("update_mode") == "missed_issue_patch_v2":
        from opspilot.evolution.replay import validate_candidate

        confirmation = (
            getattr(args, "confirmation_ids", None)
            or splits.validation[len(splits.validation) // 2 :]
        )
        evaluator = CloudOpsEvaluator(args.benchmark_root)

        async def replay(case_id, override):
            row = await service.run(
                model,
                CloudOpsEnvironment(args.benchmark_root, case_id, evaluator.query(case_id)),
                RunConfig(
                    mode="evolved", explicit_feedback=False, case_id=case_id, split="validation"
                ),
                skill_overrides=[override] if override else None,
            )
            reference = evaluator.reference(case_id)
            report = row.get("report") or {}
            return {
                "case_id": case_id,
                "session_id": row["id"],
                "status": row["status"],
                "score": int(
                    report.get("component") == reference["fault_object"]
                    and report.get("fault_type") == reference["root_cause"]
                ),
                "model_calls": row["metrics"]["model_calls"],
                "metrics": row["metrics"],
                "problem_family": reference["root_cause"],
            }

        result = await validate_candidate(
            EvolutionEngine(service), args.version, splits, replay, confirmation_ids=confirmation
        )
        return {"version": args.version, "activated": result["accepted"], **result}

    async def evaluate(case_id, override):
        row = await case_run(
            service, model, args.benchmark_root, case_id, "evolved", "validation", override
        )
        if row["status"] != "completed":
            raise ValueError("Validation execution failed; candidate not activated")
        return float(row["evaluation"]["joint_accuracy"])

    accepted = await EvolutionEngine(service).validate(args.version, splits, evaluate)
    return {"version": args.version, "activated": accepted}
