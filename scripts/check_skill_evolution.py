"""真实Skill候选生成与独立回放；只读历史，验证失败不替换、不重新生成。"""

import asyncio
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from zipfile import ZipFile

from opspilot.config import Settings
from opspilot.environments.cloudops import CloudOpsEnvironment
from opspilot.evaluation.cloudops import CloudOpsEvaluator
from opspilot.evaluation.splits import DatasetSplits
from opspilot.evolution.engine import EvolutionEngine
from opspilot.evolution.learning import eligible_misses
from opspilot.evolution.replay import validate_candidate
from opspilot.evolution.skills import SkillLoader, parse_skill
from opspilot.harness.agent import AgentEvent
from opspilot.harness.llm.client import LLMClient
from opspilot.orchestration.service import DiagnosisService, RunConfig
from scripts.check_feedback_effect import save
from scripts.feedback_ablation import source_digest


async def main(prepare_only=False):
    directory = Path("results") / (
        "skill-evolution-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    )
    directory.mkdir(exist_ok=False)
    source = Path("results/feedback-effect-20261214T232411Z")
    historical = json.loads((source / "summary.json").read_text())
    chosen = [r for r in historical["runs"] if r["mode"] == "dynamic"][:6]
    sources = [r["case_id"] for r in chosen]
    all_splits = json.loads(Path("results/full-benchmark-20261213-v1/plan.json").read_text())[
        "splits"
    ]
    pool = sorted(
        set(all_splits["validation"]) - set(sources),
        key=lambda x: hashlib.sha256(("skill-v1:" + x).encode()).hexdigest(),
    )
    cases = pool[:8]
    splits = DatasetSplits(accumulation=sources, validation=cases, test=[])
    config = RunConfig(
        mode="evolved",
        explicit_feedback=False,
        max_agents=4,
        concurrency=2,
        worker_timeout=180,
        split="validation",
    )
    plan = {
        "model": Settings().llm_model,
        "sources": sources,
        "validation": cases[:4],
        "confirmation": cases[4:],
        "selection": "SHA256(skill-v1:case_id) from pre-existing validation split; no selection by outcome",
        "config": config.model_dump(mode="json"),
        "source_hash": source_digest(),
        "criteria": "Each fold: all reports complete, each candidate joint score >= baseline; accuracy gain OR >=5% fewer model requests. Pilot threshold, no significance claim.",
        "request_timeout": 120,
        "sdk_retries": 0,
        "sdk_max_output_tokens": None,
        "notes": [
            "Single candidate, no validation feedback returned to generator",
            "No final-test cases used",
            "Generation cost reported separately; no claim of training model parameters",
        ],
    }
    save(directory / "plan.json", plan)
    with ZipFile(directory / "source.zip", "w") as archive:
        for path in (
            sorted(Path("opspilot").rglob("*.py"))
            + sorted(Path("skills").glob("*/SKILL.md"))
            + [Path(__file__)]
        ):
            archive.write(path, str(path))
    service = DiagnosisService(directory / "sessions.sqlite3")
    with closing(
        sqlite3.connect((source / "sessions.sqlite3").resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        for r in chosen:
            status, payload = db.execute(
                "SELECT status,payload FROM sessions WHERE id=?", (r["session_id"],)
            ).fetchone()
            service.sessions.put(
                r["session_id"], status, {**json.loads(payload), "evaluation": r["final_score"]}
            )
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='learning_feedback'"
            ).fetchone():
                from opspilot.evolution.learning import stored_feedback

                stored_feedback(service, r["session_id"])
                for fid, sid, payload in db.execute(
                    "SELECT id,session_id,payload FROM learning_feedback WHERE session_id=?",
                    (r["session_id"],),
                ).fetchall():
                    with sqlite3.connect(service.db) as target:
                        target.execute(
                            "INSERT OR IGNORE INTO learning_feedback VALUES(?,?,?)",
                            (fid, sid, payload),
                        )
            events = db.execute(
                "SELECT run_id,agent_name,kind,step,data,timestamp FROM agent_events WHERE json_extract(data,'$.session_id')=? ORDER BY id",
                (r["session_id"],),
            ).fetchall()
            for run, agent, kind, step, data, timestamp in events:
                service.events.append(
                    AgentEvent(run, agent, kind, step, json.loads(data), timestamp)
                )
    if not eligible_misses(service, [service.sessions.get(r["session_id"]) for r in chosen]):
        save(
            directory / "RESULT.json",
            {
                "accepted": False,
                "reason": "no_confirmed_missed_issue_feedback",
                "real_model_calls": 0,
            },
        )
        print("No confirmed missed-issue feedback; no model called", flush=True)
        return
    settings = Settings().model_copy(
        update={"llm_timeout": 120, "llm_max_retries": 0, "llm_max_output_tokens": None}
    )
    evaluator = CloudOpsEvaluator("/Users/jiashucao/code/Cloud-OpsBench")
    engine = EvolutionEngine(service)
    print("PLAN_SAVED " + str(directory), flush=True)
    async with LLMClient(settings) as model:
        versions = await engine.propose(model, [r["session_id"] for r in chosen])
        if len(versions) != 1:
            save(
                directory / "RESULT.json",
                {"accepted": False, "reason": "candidate_generation_failed", "versions": versions},
            )
            return
        version = versions[0]
        candidate = service.skills.get(version)
        save(directory / "candidate.json", candidate)
        (directory / "CANDIDATE_SKILL.md").write_text(candidate["markdown"])
        meta = parse_skill(candidate["markdown"])
        if meta["name"] != "collaboration-evidence" or meta["kind"] != "collaboration":
            save(
                directory / "RESULT.json",
                {"accepted": False, "reason": "candidate_not_expected_collaboration_skill"},
            )
            return
        (directory / "BASELINE_SKILL.md").write_text(
            SkillLoader("skills", service.skills).load(meta["name"])
        )
        old_markdown = SkillLoader("skills", service.skills).load(meta["name"])
        if candidate["markdown"].strip() == old_markdown.strip():
            save(directory / "RESULT.json", {"accepted": False, "reason": "unchanged_candidate"})
            return
        if any(case in candidate["markdown"] for case in sources):
            save(
                directory / "RESULT.json", {"accepted": False, "reason": "case_specific_candidate"}
            )
            return
        if prepare_only:
            save(directory / "READY.json", {"version": version, "policy_precheck": "passed"})
            print("CANDIDATE_READY " + str(directory), flush=True)
            return
        records = []

        async def evaluate(case, markdown):
            if source_digest() != plan["source_hash"]:
                raise RuntimeError("Frozen source changed")
            arm = "candidate" if markdown == candidate["markdown"] else "baseline"
            print("START " + case + " " + arm, flush=True)
            env = CloudOpsEnvironment(
                "/Users/jiashucao/code/Cloud-OpsBench", case, evaluator.query(case)
            )
            row = await service.run(
                model,
                env,
                config.model_copy(update={"case_id": case}),
                skill_overrides=[markdown] if markdown else None,
            )
            # 仅可信评测读取答案，不进入任何Agent提示或候选生成上下文。
            reference = evaluator.reference(case)
            report = row.get("report") or {}
            score = int(
                report.get("component") == reference["fault_object"]
                and report.get("fault_type") == reference["root_cause"]
            )
            result = {
                "case_id": case,
                "arm": arm,
                "session_id": row["id"],
                "status": row["status"],
                "score": score,
                "problem_family": reference["root_cause"],
                "model_calls": row["metrics"]["model_calls"],
                "metrics": row["metrics"],
                "report": row.get("report"),
                "error": row.get("error"),
            }
            records.append(result)
            save(directory / f"run-{len(records)}.json", result)
            save(directory / "progress.json", {"finished": len(records), "planned": 16})
            print(
                "DONE "
                + json.dumps(
                    {k: result[k] for k in ["case_id", "arm", "status", "score", "model_calls"]}
                ),
                flush=True,
            )
            return result

        result = await validate_candidate(
            engine, version, splits, evaluate, confirmation_ids=cases[4:]
        )
        result.update(
            {
                "generation": [
                    r
                    for r in service.sessions.list()
                    if r.get("config", {}).get("split") == "evolution"
                ],
                "plan": plan,
                "version": service.skills.get(version),
                "source_unchanged": source_digest() == plan["source_hash"],
            }
        )
        save(directory / "RESULT.json", result)
        print(
            "FINAL "
            + json.dumps({k: result[k] for k in ["accepted", "validation", "confirmation"]}),
            flush=True,
        )


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--prepare", action="store_true")
    args = parser.parse_args()
    asyncio.run(main(args.prepare))
