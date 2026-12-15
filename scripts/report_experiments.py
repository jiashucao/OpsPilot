"""预先冻结样本的真实汇报实验；不改候选、不替换失败、断点只跳过已执行步骤。"""

import argparse
import asyncio
import csv
import hashlib
import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

from opspilot.config import Settings
from opspilot.environments.cloudops import CloudOpsEnvironment
from opspilot.evaluation.cloudops import CloudOpsEvaluator
from opspilot.evolution.replay import transfer_gate
from opspilot.evolution.skills import parse_skill
from opspilot.harness.llm.client import LLMClient
from opspilot.orchestration.service import DiagnosisService, RunConfig
from scripts.check_feedback_effect import effect_counts, save
from scripts.feedback_ablation import source_digest
from scripts.skill_learning_trial import stop_provider_failure

SOURCE = Path("results/skill-learning-20261215T044123505897Z")
SPLITS = Path("results/full-benchmark-20261213-v1/plan.json")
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


def prepare(root):
    settings = Settings()
    splits = json.loads(SPLITS.read_text())["splits"]
    used = known_cases()
    feedback = select_cases(splits["accumulation"], used, 1)
    skill = select_cases(
        splits["validation"],
        used,
        2,
        [
            "boutique/admission",
            "boutique/performance",
            "boutique/service",
            "trainticket/performance",
            "trainticket/runtime",
            "trainticket/service",
        ],
    )
    assert len(feedback) == len(skill) == 12
    assert not set(feedback + skill) & set(splits["test"])
    root = Path(root).resolve()
    for case in feedback + skill:
        if not (root / "benchmark" / case / "tool_cache.json").is_file():
            raise ValueError("Frozen case lacks actual tool cache")
    directory = Path("results") / (
        "report-experiments-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    )
    directory.mkdir(exist_ok=False)
    with (
        closing(
            sqlite3.connect((SOURCE / "sessions.sqlite3").resolve().as_uri() + "?mode=ro", uri=True)
        ) as src,
        closing(sqlite3.connect(directory / "sessions.sqlite3")) as dst,
    ):
        src.backup(dst)
    service = DiagnosisService(directory / "sessions.sqlite3")
    candidate = service.skills.get(1)
    baseline = [p.read_text() for p in sorted((SOURCE / "versions/v0").glob("*.md"))]
    target_name = candidate["name"]
    old = next(m for m in baseline if parse_skill(m)["name"] == target_name)
    if old != json.loads(candidate["provenance"])["base_markdown"]:
        raise ValueError("Frozen baseline no longer matches candidate parent")
    versions = directory / "versions"
    versions.mkdir()
    save(versions / "candidate.json", candidate)
    save(versions / "baseline.json", baseline)
    (versions / "V1-SKILL.md").write_text(candidate["markdown"])
    (versions / "V0-SKILL.md").write_text(old)
    (versions / "changes.diff").write_text(json.loads(candidate["provenance"])["diff"])
    config = RunConfig(
        mode="evolved",
        explicit_feedback=False,
        timeout=600,
        worker_timeout=180,
        max_agents=4,
        concurrency=2,
    )
    tasks = []
    # 交错两个实验，每个案例两组连续运行；首组顺序交替，单机只有一个诊断任务。
    for i in range(12):
        for study, case, arms in (
            ("feedback", feedback[i], ["off", "on"]),
            ("skill", skill[i], ["baseline", "candidate"]),
        ):
            for arm in arms if i % 2 == 0 else reversed(arms):
                tasks.append({"study": study, "case_id": case, "arm": arm})
    source_records = [
        r
        for r in service.sessions.list()
        if r["id"] in json.loads(candidate["provenance"])["sessions"]
    ]
    source_cases = {r["config"]["case_id"] for r in source_records}
    assert not source_cases & set(skill)
    manifest = {
        c: hashlib.sha256((root / "benchmark" / c / "tool_cache.json").read_bytes()).hexdigest()
        for c in feedback + skill
    }
    plan = {
        "model": settings.llm_model,
        "root": str(root),
        "feedback_cases": feedback,
        "skill_cases": skill,
        "tasks": tasks,
        "planned": len(tasks),
        "source_hash": source_digest(),
        "runner_hash": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "config": config.model_dump(mode="json"),
        "sdk_retries": 0,
        "request_timeout": 120,
        "max_output_tokens": None,
        "candidate_digest": candidate["digest"],
        "learning_source": str(SOURCE),
        "learning_source_cases": sorted(source_cases),
        "prior_sessions": [r["id"] for r in service.sessions.list()],
        "discovery": skill[::2],
        "confirmation": skill[1::2],
        "selection": "Exclude all previously executed case IDs; fixed SHA256 order within public category strata. No reference labels or outcomes used for selection.",
        "scope": "12 feedback accumulation pilots plus 12 independent candidate validation cases; one repetition, descriptive evidence, no significance claim; no activation or candidate regeneration",
        "failures": "All failed/cancelled arms retained and never retried; provider access failure stops remaining paid calls",
        "snapshot_hashes": manifest,
    }
    save(directory / "plan.json", plan)
    with ZipFile(directory / "source.zip", "w") as archive:
        for path in (
            sorted(Path("opspilot").rglob("*.py"))
            + sorted(Path("skills").glob("*/SKILL.md"))
            + [Path(__file__)]
        ):
            archive.write(path, str(path))
    save(directory / "progress.json", {"status": "prepared", "completed": 0, "planned": len(tasks)})
    print(directory, flush=True)
    return directory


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


def write_report(directory, plan, rows, state, reason=None):
    summaries = comparisons(rows)
    candidate = json.loads((directory / "versions/candidate.json").read_text())
    families = {s["problem_family"] for s in json.loads(candidate["provenance"])["missed_issues"]}
    skill = {
        c: {r["arm"]: r for r in rows if r["study"] == "skill" and r["case_id"] == c}
        for c in plan["skill_cases"]
    }
    gates = {}
    for fold in ("discovery", "confirmation"):
        complete = [
            {"case_id": c, **skill[c]}
            for c in plan[fold]
            if set(skill[c]) == {"baseline", "candidate"}
        ]
        gates[fold] = (
            transfer_gate(complete, families)
            if complete and len(complete) == len(plan[fold])
            else {"accepted": False, "reason": "pending_cases"}
        )
    result = {
        "status": state,
        "reason": reason,
        "planned": plan["planned"],
        "completed": len(rows),
        "comparisons": summaries,
        "transfer_gates": gates,
        "candidate_activated": False,
        "runs": rows,
        "learning_cost_source": str(SOURCE),
        "scope": plan["scope"],
    }
    save(directory / "RESULT.json", result)
    save(
        directory / "progress.json",
        {k: result[k] for k in ("status", "reason", "planned", "completed")},
    )
    lines = [
        "# 自反馈与 Skill 自进化：新增真实对照",
        "",
        f"状态：{state}；已执行 {len(rows)}/{plan['planned']}；模型 {plan['model']}。",
        "",
        "案例在调用前固定，失败未替换。诊断600秒，子任务180秒；Token/调用/轮数不限；请求120秒，SDK零重试。",
        "",
    ]
    for study, title in (("feedback", "任务内自反馈"), ("skill", "冻结 V1 的独立案例验证")):
        s = summaries[study]
        lines += [
            "## " + title,
            "",
            "| 组别 | 完成/已执行 | 组件正确率 | 类型正确率 | 联合正确率 | 秒 | 已知Token | 模型调用 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for arm, a in s["arms"].items():
            fmt = lambda k, a=a: f"{a[k]:.1%}" if a[k] is not None else "待运行"
            lines.append(
                f"| {arm} | {a['completed']}/{a['n']} | {fmt('component_accuracy')} | {fmt('fault_type_accuracy')} | {fmt('joint_accuracy')} | {a['elapsed_seconds']:.1f} | {a['tokens']:,} | {a['model_calls']} |"
            )
        lines += [
            "",
            f"完整答案配对 {s['paired']}；正确性改善 {s['wins']}、退步 {s['losses']}。",
            f"两组均完成且用量齐全的资源配对 {s['complete_resource_pairs']}；资源节省只能解释该子集，不能将失败或缺失用量当作节省。",
            "",
        ]
    lines += [
        "## 逐例与机制证据",
        "",
        "| 实验 | 案例 | 组别 | 状态 | 组件 / 类型 | 联合正确 | 秒 / Token / 模型调用 | 反馈数 / 目标Skill加载Worker数 |",
        "|---|---|---|---|---|---:|---|---|",
    ]
    for r in rows:
        report, m = r.get("report") or {}, r["metrics"]
        lines.append(
            f"| {r['study']} | {r['case_id']} | {r['arm']} | {r['status']} | {report.get('component')} / {report.get('fault_type')} | {r['score']} | {m['elapsed_seconds']:.1f} / {m['tokens']} / {m['model_calls']} | {r['feedback_effect']['feedback_count']} / {r['skill_injection']['matching_worker_count']} |"
        )
    lines += [
        "",
        "## 范围与学习成本",
        "",
        "Skill 候选使用已有3例积累纠错生成的 V1，未根据本批验证结果重写；候选仍未激活。学习复核和生成成本见原学习库，不混入本批诊断，也不能当作免费。",
        "本批Skill案例均未用于候选生成；不同于原先的同案例复测。仅一次重复，是描述性小样本，不能宣称显著提升。自反馈和Skill分别比较，不跨不同案例集合比较绝对正确率。",
        "原历史实验和所有失败保留。CSV/JSON与SQLite记录可核查，标准答案不进入正式诊断上下文。",
        "",
    ]
    if reason:
        lines += ["本批停止原因：" + reason, ""]
    (directory / "REPORT.md").write_text("\n".join(lines))
    with (directory / "metrics.csv").open("w", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "study",
                "case_id",
                "arm",
                "status",
                "score",
                "session_id",
                *METRICS,
                "usage_complete",
            ],
        )
        writer.writeheader()
        for r in rows:
            writer.writerow(
                {
                    **{
                        k: r[k]
                        for k in ("study", "case_id", "arm", "status", "score", "session_id")
                    },
                    **{k: r["metrics"].get(k) for k in (*METRICS, "usage_complete")},
                }
            )


async def run(directory):
    directory = Path(directory)
    plan = json.loads((directory / "plan.json").read_text())
    if (
        source_digest() != plan["source_hash"]
        or hashlib.sha256(Path(__file__).read_bytes()).hexdigest() != plan["runner_hash"]
    ):
        raise ValueError("Frozen source changed; start new batch")
    settings = Settings().model_copy(
        update={"llm_timeout": 120, "llm_max_retries": 0, "llm_max_output_tokens": None}
    )
    if settings.llm_model != plan["model"]:
        raise ValueError("Frozen model changed")
    service = DiagnosisService(directory / "sessions.sqlite3")
    evaluator = CloudOpsEvaluator(plan["root"])
    baseline = json.loads((directory / "versions/baseline.json").read_text())
    candidate = json.loads((directory / "versions/candidate.json").read_text())
    updated = [m for m in baseline if parse_skill(m)["name"] != candidate["name"]] + [
        candidate["markdown"]
    ]
    rows = (
        json.loads((directory / "RESULT.json").read_text())["runs"]
        if (directory / "RESULT.json").exists()
        else []
    )
    if (directory / "active.json").exists():
        active = json.loads((directory / "active.json").read_text())
        if active and active.get("session_id") not in {r["session_id"] for r in rows}:
            raise ValueError(
                "Unarchived prior arm; recover its SQLite result before continuing, never repeat paid work"
            )
    write_report(directory, plan, rows, "running")
    try:
        for task in plan["tasks"]:
            if any(all(r[k] == task[k] for k in ("study", "case_id", "arm")) for r in rows):
                print("SKIP " + json.dumps(task), flush=True)
                continue
            if source_digest() != plan["source_hash"]:
                raise ValueError("Frozen source changed")
            if (directory / "STOP").exists():
                raise RuntimeError("manual_stop")
            case, study, arm = task["case_id"], task["study"], task["arm"]
            config = RunConfig.model_validate(
                {
                    **plan["config"],
                    "case_id": case,
                    "mode": "dynamic" if study == "feedback" else "evolved",
                    "explicit_feedback": arm == "on" if study == "feedback" else False,
                    "split": "accumulation" if study == "feedback" else "validation",
                }
            )
            snapshot = evaluator.root / "benchmark" / case / "tool_cache.json"
            if hashlib.sha256(snapshot.read_bytes()).hexdigest() != plan["snapshot_hashes"][case]:
                raise ValueError("Frozen environment snapshot changed")
            sid = uuid4().hex
            save(directory / "active.json", {**task, "session_id": sid})
            print("START " + json.dumps({**task, "session_id": sid}), flush=True)
            async with LLMClient(settings) as model:
                result = await service.run(
                    model,
                    CloudOpsEnvironment(evaluator.root, case, evaluator.query(case)),
                    config,
                    session_id=sid,
                    skill_overrides=updated
                    if study == "skill" and arm == "candidate"
                    else baseline,
                )
            evaluation = evaluator.evaluate(
                case, result.get("report"), service.events.session_events(sid)
            )
            events = service.events.session_events(sid)
            expected = (
                candidate["digest"]
                if arm == "candidate"
                else hashlib.sha256(
                    next(
                        m for m in baseline if parse_skill(m)["name"] == candidate["name"]
                    ).encode()
                ).hexdigest()
            )
            loaded = [e["data"] for e in events if e["kind"] == "skills_loaded"]
            matching = sum(s["digest"] == expected for e in loaded for s in e.get("skills", []))
            row = {
                **task,
                "session_id": sid,
                "status": result["status"],
                "metrics": result["metrics"],
                "report": result.get("report"),
                "error": result.get("error"),
                "evaluation": evaluation,
                "score": evaluation["joint_accuracy"],
                "problem_family": evaluation["reference"]["fault_type"],
                "model_calls": result["metrics"]["model_calls"],
                "feedback_effect": effect_counts(result.get("feedback", [])),
                "skill_injection": {
                    "expected_digest": expected,
                    "matching_worker_count": matching,
                    "events": loaded,
                },
            }
            service.sessions.put(
                sid,
                result["status"],
                {
                    **result,
                    "evaluation": evaluation,
                    "experiment": {**task, "batch": directory.name},
                    "skill_injection": row["skill_injection"],
                },
            )
            rows.append(row)
            save(directory / f"run-{len(rows):03d}.json", row)
            save(directory / "active.json", {})
            write_report(directory, plan, rows, "running")
            print(
                "DONE "
                + json.dumps(
                    {
                        **task,
                        "status": result["status"],
                        "score": row["score"],
                        "metrics": row["metrics"],
                        "skill_loaded": matching,
                    }
                ),
                flush=True,
            )
            stop_provider_failure(service, sid)
        write_report(directory, plan, rows, "completed")
        print("COMPLETED " + str(directory), flush=True)
    except BaseException as exc:  # noqa: BLE001 - 中断保留结果，不记录底层异常正文。
        write_report(directory, plan, rows, "interrupted", type(exc).__name__)
        print("INTERRUPTED " + type(exc).__name__ + "; no automatic retry", flush=True)
        raise RuntimeError("Experiment stopped; inspect saved events") from None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--real", action="store_true")
    parser.add_argument("--directory")
    parser.add_argument("--root", default="/Users/jiashucao/code/Cloud-OpsBench")
    args = parser.parse_args()
    if args.prepare:
        prepare(args.root)
    elif args.real and args.directory:
        asyncio.run(run(args.directory))
    else:
        parser.error("Use --prepare or --real --directory <frozen batch>")
