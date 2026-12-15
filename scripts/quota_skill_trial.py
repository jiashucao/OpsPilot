"""探索性专项：只用积累配额漏检生成一次候选，固定新验证与控制例；保留前一混合实验。"""

import argparse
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
from opspilot.evolution.replay import validate_candidate
from opspilot.evolution.review import review_diagnosis
from opspilot.harness.agent import AgentEvent
from opspilot.harness.llm.client import LLMClient
from opspilot.orchestration.service import DiagnosisService, RunConfig
from scripts.check_feedback_effect import save
from scripts.feedback_ablation import source_digest
from scripts.report_experiments import SOURCE, SPLITS, known_cases
from scripts.skill_learning_trial import export_versions, stop_provider_failure

FAMILY = "namespace_service_quota_exceeded"


def prepare(parent):
    parent = Path(parent)
    prior = json.loads((parent / "plan.json").read_text())
    blocked = known_cases() | {t["case_id"] for t in prior["tasks"]}
    pool = set(json.loads(SPLITS.read_text())["splits"]["validation"]) - blocked
    evaluator = CloudOpsEvaluator(prior["root"])
    ranked = sorted(
        pool, key=lambda c: hashlib.sha256(("quota-followup-20261215:" + c).encode()).hexdigest()
    )
    targets = [c for c in ranked if evaluator.reference(c)["root_cause"] == FAMILY][:2]
    controls = [
        next(c for c in ranked if c.startswith(prefix))
        for prefix in ("boutique/startup/", "trainticket/startup/")
    ]
    if len(targets) != 2:
        raise ValueError(
            "Need two unused validation examples in learned family; do not draw final-test cases"
        )
    cases = [targets[0], controls[0], targets[1], controls[1]]
    source = json.loads((parent / "run-001.json").read_text())
    if (
        source["case_id"] != "boutique/admission/45"
        or source["status"] != "completed"
        or source["score"]
    ):
        raise ValueError("Expected frozen completed accumulation miss")
    directory = Path("results") / (
        "quota-evolution-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    )
    directory.mkdir(exist_ok=False)
    # 原学习库只读复制，保留V1的完整版本与原始来源，V1仍未激活。
    with (
        closing(
            sqlite3.connect((SOURCE / "sessions.sqlite3").resolve().as_uri() + "?mode=ro", uri=True)
        ) as src,
        closing(sqlite3.connect(directory / "sessions.sqlite3")) as dst,
    ):
        src.backup(dst)
    service = DiagnosisService(directory / "sessions.sqlite3")
    with closing(
        sqlite3.connect((parent / "sessions.sqlite3").resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        status, payload = db.execute(
            "SELECT status,payload FROM sessions WHERE id=?", (source["session_id"],)
        ).fetchone()
        payload = json.loads(payload)
        if payload["config"]["split"] != "accumulation":
            raise ValueError("Never learn validation/test failures")
        service.sessions.put(source["session_id"], status, payload)
        for run_id, name, kind, step, data, timestamp in db.execute(
            "SELECT run_id,agent_name,kind,step,data,timestamp FROM agent_events WHERE json_extract(data,'$.session_id')=? ORDER BY id",
            (source["session_id"],),
        ):
            service.events.append(AgentEvent(run_id, name, kind, step, json.loads(data), timestamp))
    config = RunConfig(
        mode="evolved",
        explicit_feedback=False,
        worker_timeout=180,
        max_agents=4,
        concurrency=2,
        split="validation",
    )
    plan = {
        "source_hash": source_digest(),
        "runner_hash": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "model": Settings().llm_model,
        "root": prior["root"],
        "parent": str(parent),
        "source_session": source["session_id"],
        "source_case": source["case_id"],
        "target_family": FAMILY,
        "targets": targets,
        "controls": controls,
        "cases": cases,
        "discovery": cases[:2],
        "confirmation": cases[2:],
        "config": config.model_dump(mode="json"),
        "planned_diagnoses": 8,
        "request_timeout": 120,
        "sdk_retries": 0,
        "output_token_cap": None,
        "selection": "Exploratory targeted follow-up, not replacement of mixed pilot. Trusted evaluator labels used ONLY to stratify two unused quota cases, plus fixed hash-selected startup controls; never passed to candidate generator or diagnosis. No final-test cases.",
        "candidate_policy": "One review + one proposal from accumulation miss only; no validation feedback supplied to generator, no regeneration/replacement after outcomes.",
        "scope": "Two new quota instances and two startup controls, one pass; cannot infer overall Cloud-OpsBench improvement or statistical significance.",
        "prior_sessions": [r["id"] for r in service.sessions.list()],
        "snapshot_hashes": {
            c: hashlib.sha256(
                (evaluator.root / "benchmark" / c / "tool_cache.json").read_bytes()
            ).hexdigest()
            for c in cases
        },
    }
    save(directory / "plan.json", plan)
    with ZipFile(directory / "source.zip", "w") as archive:
        for p in (
            sorted(Path("opspilot").rglob("*.py"))
            + sorted(Path("skills").glob("*/SKILL.md"))
            + [Path(__file__)]
        ):
            archive.write(p, str(p))
    save(directory / "progress.json", {"status": "prepared", "planned": 8, "completed": 0})
    print(directory, flush=True)
    return directory


def checkpoint(directory, plan, rows, status, result=None):
    groups = {}
    for arm in ("baseline", "candidate"):
        group = [r for r in rows if r["arm"] == arm]
        groups[arm] = {
            "n": len(group),
            "completed": sum(r["status"] == "completed" for r in group),
            "joint_correct": sum(r["score"] for r in group),
            "usage_complete": all(r["metrics"].get("usage_complete", False) for r in group),
            **{
                k: sum(r["metrics"].get(k, 0) for r in group)
                for k in ("tokens", "model_calls", "tool_calls", "elapsed_seconds")
            },
        }
    payload = {
        "status": status,
        "planned": 8,
        "completed": len(rows),
        "groups": groups,
        "runs": rows,
        "validation": result,
    }
    save(directory / "RESULT.json", payload)
    save(directory / "progress.json", {k: payload[k] for k in ("status", "planned", "completed")})
    lines = [
        "# 配额诊断Skill：独立专项进化验证",
        "",
        f"状态：{status}；已执行{len(rows)}/8次诊断。",
        "",
        "这是混合场景实验之后的新探索性专项，前一批全部结果保留，不取代或合并。样本按故障类别分层：2个未用过的配额实例 + 2个startup控制例，不代表全数据集。候选仅由积累案例45的真实漏检复核生成，没有使用任何验证失败作为学习输入。",
        "",
        "| 组别 | 完成/已执行 | 联合正确 | 已知Token | 秒 | 模型调用 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for arm, g in groups.items():
        lines.append(
            f"| {arm} | {g['completed']}/{g['n']} | {g['joint_correct']}/{g['n']} | {g['tokens']} | {g['elapsed_seconds']:.2f} | {g['model_calls']} |"
        )
    lines += [
        "",
        "| 案例 | 组别 | 状态 | 组件 / 类型 | 联合正确 | Skill正文注入Worker数 |",
        "|---|---|---|---|---:|---:|",
    ]
    for r in rows:
        report = r.get("report") or {}
        lines.append(
            f"| {r['case_id']} | {r['arm']} | {r['status']} | {report.get('component')} / {report.get('fault_type')} | {r['score']} | {r['injected_workers']} |"
        )
    lines += [
        "",
        "资源总量含所有失败；用量不完整不能视作节省。复核/候选生成的一次性成本单列learning-sessions.json，不混入诊断。通过独立discovery/confirmation门禁只会激活本实验库版本，不修改网页主工作库。",
        "",
        "门禁结果：",
        "```json",
        json.dumps(result, ensure_ascii=False, indent=2),
        "```",
        "",
    ]
    (directory / "REPORT.md").write_text("\n".join(lines))


async def run(directory):
    directory = Path(directory)
    plan = json.loads((directory / "plan.json").read_text())
    if (directory / "STARTED.json").exists():
        raise ValueError("No implicit generation/diagnosis retry; inspect preserved result first")
    if (
        source_digest() != plan["source_hash"]
        or hashlib.sha256(Path(__file__).read_bytes()).hexdigest() != plan["runner_hash"]
    ):
        raise ValueError("Frozen source changed")
    settings = Settings().model_copy(
        update={"llm_timeout": 120, "llm_max_retries": 0, "llm_max_output_tokens": None}
    )
    if settings.llm_model != plan["model"]:
        raise ValueError("Frozen model changed")
    save(directory / "STARTED.json", {"started": datetime.now(UTC).isoformat()})
    service = DiagnosisService(directory / "sessions.sqlite3")
    evaluator = CloudOpsEvaluator(plan["root"])
    engine = EvolutionEngine(service)
    rows = []
    checkpoint(directory, plan, rows, "review")
    try:
        reference = evaluator.reference(plan["source_case"])
        async with LLMClient(settings) as model:
            review = await review_diagnosis(
                service,
                model,
                CloudOpsEnvironment(
                    evaluator.root, plan["source_case"], evaluator.query(plan["source_case"])
                ),
                plan["source_session"],
                {"component": reference["fault_object"], "fault_type": reference["root_cause"]},
                timeout=600,
            )
            save(directory / "review.json", review)
            stop_provider_failure(service, review["session_id"])
            if not review["accepted"]:
                checkpoint(directory, plan, rows, "no_verified_finding", review)
                return
            versions = await engine.propose(model, [plan["source_session"], review["session_id"]])
        new_learning = [r for r in service.sessions.list() if r["id"] not in plan["prior_sessions"]]
        save(directory / "learning-sessions.json", new_learning)
        for r in new_learning:
            stop_provider_failure(service, r["id"])
        if len(versions) != 1:
            checkpoint(directory, plan, rows, "no_candidate", {"versions": versions})
            return
        version = versions[0]
        candidate = service.skills.get(version)
        if any(
            m["problem_family"] != FAMILY
            for m in json.loads(candidate["provenance"]).get("missed_issues", [])
        ):
            raise ValueError("Candidate contains unrelated learning sources")
        baseline = [
            {"name": p.parent.name, "markdown": p.read_text()}
            for p in sorted(Path("skills").glob("*/SKILL.md"))
        ]
        export_versions(service, directory, baseline)
        save(directory / "candidate.json", candidate)
        original = json.loads(candidate["provenance"])["base_markdown"]
        config = RunConfig.model_validate(plan["config"])
        splits = DatasetSplits(accumulation=[plan["source_case"]], validation=plan["cases"])

        async def evaluate(case, markdown):
            if source_digest() != plan["source_hash"]:
                raise ValueError("Frozen source changed")
            snapshot = evaluator.root / "benchmark" / case / "tool_cache.json"
            if hashlib.sha256(snapshot.read_bytes()).hexdigest() != plan["snapshot_hashes"][case]:
                raise ValueError("Frozen snapshot changed")
            arm = "candidate" if markdown == candidate["markdown"] else "baseline"
            print("START " + case + " " + arm, flush=True)
            async with LLMClient(settings) as model:
                result = await service.run(
                    model,
                    CloudOpsEnvironment(evaluator.root, case, evaluator.query(case)),
                    config.model_copy(update={"case_id": case}),
                    skill_overrides=[markdown] if markdown else None,
                )
            events = service.events.session_events(result["id"])
            score = evaluator.evaluate(case, result.get("report"), events)
            digest = hashlib.sha256((markdown or original or "").encode()).hexdigest()
            injected = sum(
                s["digest"] == digest
                for e in events
                if e["kind"] == "skills_loaded"
                for s in e["data"].get("skills", [])
            )
            row = {
                "case_id": case,
                "arm": arm,
                "session_id": result["id"],
                "status": result["status"],
                "metrics": result["metrics"],
                "report": result.get("report"),
                "error": result.get("error"),
                "evaluation": score,
                "score": score["joint_accuracy"],
                "problem_family": score["reference"]["fault_type"],
                "model_calls": result["metrics"]["model_calls"],
                "injected_workers": injected,
            }
            service.sessions.put(result["id"], result["status"], {**result, "evaluation": score})
            rows.append(row)
            save(directory / f"run-{len(rows):03d}.json", row)
            checkpoint(directory, plan, rows, "validation")
            print(
                "DONE "
                + json.dumps(
                    {
                        "case": case,
                        "arm": arm,
                        "status": row["status"],
                        "score": row["score"],
                        "injected": injected,
                    }
                ),
                flush=True,
            )
            stop_provider_failure(service, result["id"])
            if markdown is not None and injected == 0:
                raise ValueError("Target Skill body not injected; do not attribute outcome to it")
            return row

        result = await validate_candidate(
            engine, version, splits, evaluate, confirmation_ids=plan["confirmation"]
        )
        checkpoint(directory, plan, rows, "completed", result)
        save(directory / "final-version.json", service.skills.get(version))
    except BaseException as exc:  # noqa: BLE001 - 保留原始实验、不记录底层异常正文。
        checkpoint(
            directory,
            plan,
            rows,
            "interrupted",
            {"error_type": type(exc).__name__, "no_retry": True},
        )
        raise RuntimeError("Stopped; preserved all existing paid steps") from None
    finally:
        learning = [
            r
            for r in service.sessions.list()
            if r["id"] not in plan["prior_sessions"]
            and (r.get("role") or r["id"].startswith("evolution-"))
        ]
        save(directory / "learning-sessions.json", learning)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent", default="results/report-experiments-20261215T070946Z")
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--real", action="store_true")
    parser.add_argument("--directory")
    args = parser.parse_args()
    if args.prepare:
        prepare(args.parent)
    elif args.real and args.directory:
        asyncio.run(run(args.directory))
    else:
        parser.error("Use --prepare, or --real --directory <prepared batch>")
