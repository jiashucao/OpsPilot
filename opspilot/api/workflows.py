"""网页手动触发进化与批量评测，复用核心服务；所有付费动作均由明确POST启动。"""

import asyncio
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from opspilot.config import Settings
from opspilot.environments.cloudops import CloudOpsEnvironment
from opspilot.environments.mock import MockEnvironment
from opspilot.evaluation.cloudops import CloudOpsEvaluator
from opspilot.evaluation.splits import DatasetSplits
from opspilot.evolution.engine import EvolutionEngine
from opspilot.evolution.learning import MissedIssueInput, record_missed_issue, stored_feedback
from opspilot.evolution.replay import validate_candidate
from opspilot.evolution.review import review_diagnosis
from opspilot.evolution.skills import SkillLoader
from opspilot.harness.errors import model_error_details
from opspilot.harness.llm.client import LLMClient
from opspilot.harness.mock_model import MockModel
from opspilot.orchestration.service import DiagnosisService, Mode, RunConfig
from opspilot.persistence.jobs import JobStore


class ModelOptions(BaseModel):
    timeout: float = Field(default=120, gt=0, le=3600)
    max_retries: int = Field(default=0, ge=0, le=10)
    max_output_tokens: int | None = Field(default=None, gt=0)

    def settings(self):
        return {
            "llm_timeout": self.timeout,
            "llm_max_retries": self.max_retries,
            "llm_max_output_tokens": self.max_output_tokens,
        }


class WorkflowRequest(BaseModel):
    kind: Literal["review", "evolve", "validate", "benchmark"]
    backend: Literal["mock", "real"] = "mock"
    session_ids: list[str] = Field(default_factory=list)
    version: int | None = None
    case_ids: list[str] = Field(default_factory=list)
    confirmation_ids: list[str] = Field(default_factory=list)
    modes: list[Literal["single", "fixed", "dynamic", "feedback", "evolved"]] = ["dynamic"]
    config: RunConfig = Field(default_factory=lambda: RunConfig(mode="evolved", split="validation"))
    archive: str | None = None
    model_options: ModelOptions = Field(default_factory=ModelOptions)


def aggregate(rows):
    groups = {}
    for group in sorted({r["arm"] for r in rows}):
        selected = [r for r in rows if r["arm"] == group]
        groups[group] = {
            "n": len(selected),
            "completed": sum(r["status"] == "completed" for r in selected),
            "joint_accuracy": sum(r["evaluation"].get("joint_accuracy", 0) for r in selected)
            / len(selected),
            "component_accuracy": sum(
                r["evaluation"].get("component_accuracy", 0) for r in selected
            )
            / len(selected),
            "fault_type_accuracy": sum(
                r["evaluation"].get("fault_type_accuracy", 0) for r in selected
            )
            / len(selected),
            "usage_complete": all(r["metrics"].get("usage_complete", False) for r in selected),
            **{
                k: sum(r["metrics"].get(k, 0) for r in selected)
                for k in ("tokens", "elapsed_seconds", "model_calls", "tool_calls")
            },
        }
    return groups


def workflow_fingerprint(service):
    digest = hashlib.sha256()
    root = Path(__file__).resolve().parents[1]
    for path in sorted(root.rglob("*.py")):
        digest.update(str(path.relative_to(root)).encode())
        digest.update(path.read_bytes())
    loader = SkillLoader(service.skills_dir, service.skills)
    for meta in sorted(loader.catalog(), key=lambda m: m["name"]):
        digest.update(loader.load(meta["name"]).encode())
    return digest.hexdigest()


def install_workflows(app, service, tasks, *, allow_real, benchmark_root):
    jobs = JobStore(service.db)
    app.state.jobs = jobs
    project_results = Path(__file__).resolve().parents[2] / "results"

    def archives():
        files = list(project_results.glob("*.sqlite3")) + list(
            project_results.glob("*/sessions.sqlite3")
        )
        files += list(project_results.glob("web-jobs/*/sessions.sqlite3"))
        return {
            str(p.relative_to(project_results)): p
            for p in sorted(set(files))
            if not p.is_symlink() and p.resolve().is_relative_to(project_results.resolve())
        }

    def archive_path(key):
        found = archives().get(key)
        if found is None:
            raise HTTPException(404, "Unknown local experiment archive")
        return found

    @app.get("/api/experiments")
    async def experiments():
        return [{"id": k, "name": k, "bytes": p.stat().st_size} for k, p in archives().items()]

    @app.get("/api/experiment")
    async def experiment(archive: str):
        path = archive_path(archive)
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            runs = (
                [
                    {"id": sid, "status": status, "created": created, **json.loads(payload)}
                    for sid, status, payload, created in db.execute(
                        "SELECT id,status,payload,created FROM sessions ORDER BY created DESC"
                    )
                ]
                if "sessions" in tables
                else []
            )
            db.row_factory = sqlite3.Row
            versions = (
                [dict(r) for r in db.execute("SELECT * FROM skill_versions ORDER BY id")]
                if "skill_versions" in tables
                else []
            )
        artifacts = {}
        for name in ("plan.json", "progress.json", "RESULT.json", "REPORT.md"):
            candidate = path.parent / name
            if candidate.is_file() and not candidate.is_symlink():
                artifacts[name] = candidate.read_text()
        return {
            "archive": archive,
            "sessions": runs,
            "versions": versions,
            "read_only": True,
            "artifacts": artifacts,
        }

    @app.get("/api/jobs")
    async def list_jobs():
        return jobs.list()

    @app.get("/api/experiment/sessions/{sid}")
    async def inspect_archive_session(sid: str, archive: str):
        return await asyncio.to_thread(read_session, archive_path(archive), sid)

    def read_session(path, sid):
        with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute(
                "SELECT status,payload,created FROM sessions WHERE id=?", (sid,)
            ).fetchone()
            if row is None:
                raise HTTPException(404, "Session not found")
            result = {"id": sid, "status": row[0], **json.loads(row[1]), "created": row[2]}
            db.row_factory = sqlite3.Row
            events = [
                {**dict(r), "data": json.loads(r["data"])}
                for r in db.execute(
                    "SELECT * FROM agent_events WHERE json_extract(data,'$.session_id')=? ORDER BY id",
                    (sid,),
                )
            ]
        if (
            benchmark_root
            and result["status"] not in {"running", "queued"}
            and result.get("environment") == "CloudOpsEnvironment"
        ):
            try:
                result["evaluation"] = CloudOpsEvaluator(benchmark_root).evaluate(
                    result["config"]["case_id"], result.get("report"), events
                )
            except (OSError, ValueError, KeyError, TypeError):
                result["evaluation"] = {"status": "unavailable"}
        return {"session": result, "events": events}

    def job(job_id):
        try:
            return jobs.get(job_id)
        except KeyError:
            raise HTTPException(404, "Workflow not found") from None

    @app.get("/api/jobs/{job_id}")
    async def get_job(job_id: str):
        return job(job_id)

    @app.post("/api/jobs/{job_id}/cancel")
    async def cancel_job(job_id: str):
        row = job(job_id)
        if job_id in tasks:
            tasks[job_id].cancel()
            await asyncio.gather(tasks[job_id], return_exceptions=True)
        return job(job_id) if row["status"] in {"running", "queued"} else row

    @app.get("/api/sessions/{sid}/learning-feedback")
    async def feedback(sid: str):
        try:
            service.sessions.get(sid)
        except KeyError:
            raise HTTPException(404, "Session not found") from None
        return stored_feedback(service, sid)

    @app.post("/api/sessions/{sid}/learning-feedback")
    async def confirm_feedback(sid: str, body: MissedIssueInput):
        try:
            # 此入口的确认者是用户，不能伪装成评测器自动确认。
            return record_missed_issue(service, sid, {**body.model_dump(), "confirmed_by": "human"})
        except KeyError:
            raise HTTPException(404, "Session not found") from None
        except ValueError:
            raise HTTPException(
                422, "只接受已完成积累任务，以及同案例实际工具输出中的单行证据。"
            ) from None

    @app.get("/api/skills/{version}/export")
    async def export(version: int):
        try:
            row = service.skills.get(version)
        except ValueError:
            raise HTTPException(404, "Skill version not found") from None
        return Response(
            row["markdown"],
            media_type="text/markdown",
            headers={"Content-Disposition": f'attachment; filename="{row["name"]}-v{version}.md"'},
        )

    async def launch(body: WorkflowRequest, existing=None):
        if body.backend == "real" and not allow_real:
            raise HTTPException(403, "Real API disabled by server")
        if body.kind in {"review", "validate"} and (not benchmark_root or body.backend != "real"):
            raise HTTPException(
                422, "此操作需要真实模型与已配置的Cloud-OpsBench；Mock不能冒充真实评测。"
            )
        if body.kind == "review":
            if len(body.session_ids) != 1:
                raise HTTPException(422, "复核每次选择一个积累任务。")
            try:
                source = service.sessions.get(body.session_ids[0])
            except KeyError:
                raise HTTPException(404, "Source session not found") from None
            if (
                source["status"] != "completed"
                or source["config"]["split"] != "accumulation"
                or source.get("environment") != "CloudOpsEnvironment"
            ):
                raise HTTPException(
                    422, "只允许复核已完成的Cloud-OpsBench积累任务；验证集/最终测试集不可学习。"
                )
            reference = CloudOpsEvaluator(benchmark_root).reference(source["config"]["case_id"])
            report = source.get("report") or {}
            if (
                report.get("component") == reference["fault_object"]
                and report.get("fault_type") == reference["root_cause"]
            ):
                raise HTTPException(
                    422, "该任务最终答案已正确，不能自动标为漏检；可人工反馈其他未发现问题。"
                )
        if body.kind == "evolve":
            if not body.session_ids or len(set(body.session_ids)) != len(body.session_ids):
                raise HTTPException(422, "选择1至3个不同的积累来源任务。")
            inputs = set(body.session_ids)
            try:
                for sid in body.session_ids:
                    source = service.sessions.get(sid)
                    if source["config"]["split"] != "accumulation":
                        raise ValueError
                    for f in stored_feedback(service, sid):
                        inputs.add(f["observation_session_id"])
            except (KeyError, ValueError):
                raise HTTPException(422, "只允许选择积累任务。") from None
            if len(inputs) > 6:
                raise HTTPException(422, "本批来源与复核会话超过6条，请拆成多批，避免截断来源。")
        if body.kind in {"benchmark", "validate"}:
            if (
                not body.case_ids
                or len(set(body.case_ids)) != len(body.case_ids)
                or not body.modes
                or len(set(body.modes)) != len(body.modes)
            ):
                raise HTTPException(422, "案例与模式必须非空且不重复。")
            if body.config.split == "demo" and body.kind == "benchmark":
                raise HTTPException(422, "批量实验请显式指定积累、验证或最终测试用途。")
        if body.archive and body.kind != "validate":
            raise HTTPException(422, "历史实验库目前仅以独立副本执行Skill验证，不能原地修改。")
        jid = existing["id"] if existing else "job-" + uuid4().hex
        target = service
        if existing and body.archive:
            saved_db = Path(existing["database"]).resolve()
            if not saved_db.is_relative_to(project_results.resolve()) or not saved_db.is_file():
                raise HTTPException(422, "验证副本不可用")
            target = DiagnosisService(saved_db, service.skills_dir)
        elif body.archive:
            path = archive_path(body.archive)
            dest = project_results / "web-jobs" / jid
            dest.mkdir(parents=True)
            with (
                closing(
                    sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
                ) as source_db,
                closing(sqlite3.connect(dest / "sessions.sqlite3")) as target_db,
            ):
                source_db.backup(target_db)
            target = DiagnosisService(dest / "sessions.sqlite3", service.skills_dir)
        if body.kind == "validate":
            try:
                version = target.skills.get(body.version)
                if version["status"] != "candidate":
                    raise ValueError
                sources = [
                    target.sessions.get(s)
                    for s in json.loads(version["provenance"]).get("sessions", [])
                ]
                splits = DatasetSplits(
                    accumulation=sorted({s["config"]["case_id"] for s in sources}),
                    validation=body.case_ids,
                )
                if (
                    not sources
                    or not set(body.confirmation_ids) < set(body.case_ids)
                    or not body.confirmation_ids
                ):
                    raise ValueError
            except (KeyError, ValueError, TypeError):
                raise HTTPException(
                    422,
                    "需要候选版本、完整积累来源及互不重叠的验证/独立确认案例；历史库请选择含原始复核轨迹的来源库。",
                ) from None
        if body.backend == "real":
            try:
                settings = Settings().model_copy(update=body.model_options.settings())
            except ValueError:
                raise HTTPException(422, "Real model configuration is invalid") from None
        payload = {
            "kind": body.kind,
            "request": body.model_dump(mode="json"),
            "rows": [],
            "progress": {"completed": 0},
            "database": str(target.db),
            "auto_retry": False,
            "model": getattr(settings, "llm_model", "configured")
            if body.backend == "real"
            else "MockModel",
        }
        if existing:
            if existing.get("model") != payload["model"]:
                raise HTTPException(409, "模型配置已改变，请新建实验，不能混用旧配对。")
            if existing.get("source_hash") != workflow_fingerprint(target):
                raise HTTPException(409, "核心代码或实际Skill已改变，不能混用旧配对，请新建实验。")
            payload.update(
                {
                    k: v
                    for k, v in existing.items()
                    if k not in {"id", "status", "created", "error", "error_details"}
                }
            )
        else:
            payload["source_hash"] = workflow_fingerprint(target)
        jobs.put(jid, "queued", payload)

        before_learning = {r["id"] for r in target.sessions.list()}

        def learning_sessions():
            return [
                r
                for r in target.sessions.list()
                if r["id"] not in before_learning
                and (
                    r.get("role") == "offline_accumulation_review"
                    or r.get("config", {}).get("split") == "evolution"
                )
            ]

        async def execute(model):
            jobs.put(jid, "running", payload)
            rows = list(payload.get("rows", []))

            async def diagnose(case, arm, override=None, mode="evolved"):
                cached = next((r for r in rows if r["case_id"] == case and r["arm"] == arm), None)
                if cached is not None:
                    return cached
                if workflow_fingerprint(target) != payload["source_hash"]:
                    raise ValueError("Frozen code/Skill changed")
                config = body.config.model_copy(
                    update={
                        "mode": Mode(mode),
                        "case_id": case,
                        "split": "validation" if body.kind == "validate" else body.config.split,
                        "explicit_feedback": False
                        if body.kind == "validate" and body.config.explicit_feedback is None
                        else body.config.explicit_feedback,
                    }
                )
                evaluator = CloudOpsEvaluator(benchmark_root) if benchmark_root else None
                environment = (
                    CloudOpsEnvironment(benchmark_root, case, evaluator.query(case))
                    if body.backend == "real" and evaluator
                    else MockEnvironment()
                )
                sid = uuid4().hex
                payload.update(active_session_id=sid, active_case_id=case, active_arm=arm)
                jobs.put(jid, "running", payload)
                child = asyncio.create_task(
                    target.run(
                        model,
                        environment,
                        config,
                        session_id=sid,
                        skill_overrides=[override] if override else None,
                    )
                )
                tasks[sid] = child
                try:
                    run = await child
                finally:
                    tasks.pop(sid, None)
                return await save_run(run, case, arm)

            async def save_run(run, case, arm):
                sid = run["id"]
                evaluator = CloudOpsEvaluator(benchmark_root) if benchmark_root else None
                evaluation = (
                    await asyncio.to_thread(
                        evaluator.evaluate,
                        case,
                        run.get("report"),
                        target.events.session_events(sid),
                    )
                    if evaluator and body.backend == "real"
                    else {"status": "not_applicable"}
                )
                row = {
                    "case_id": case,
                    "arm": arm,
                    "session_id": sid,
                    "status": run["status"],
                    "metrics": run["metrics"],
                    "report": run.get("report"),
                    "error": run.get("error"),
                    "evaluation": evaluation,
                    "score": evaluation.get("joint_accuracy", 0),
                    "model_calls": run["metrics"]["model_calls"],
                    "problem_family": evaluation.get("reference", {}).get("fault_type"),
                }
                # 分数在作业中保存，不覆盖原始诊断记录。
                rows.append(row)
                payload.update(
                    rows=rows[:],
                    summary=aggregate(rows),
                    progress={
                        "completed": len(rows),
                        "planned": len(body.case_ids)
                        * (2 if body.kind == "validate" else len(body.modes)),
                    },
                )
                jobs.put(jid, "running", payload)
                failures = [
                    e["data"]
                    for e in target.events.session_events(sid)
                    if e["kind"] == "llm_failed"
                ]
                blocked = next(
                    (
                        e
                        for e in failures
                        if e.get("http_status") in {401, 402, 403, 429}
                        or e.get("error_category") == "connection_error"
                    ),
                    None,
                )
                if blocked is not None and run["status"] != "completed":
                    payload["provider_error"] = blocked
                    raise RuntimeError(
                        "Provider access unavailable; row preserved, no automatic retry"
                    )
                return row

            if (
                existing
                and payload.get("active_session_id")
                and not any(r["session_id"] == payload["active_session_id"] for r in rows)
            ):
                try:
                    partial = target.sessions.get(payload["active_session_id"])
                except KeyError:
                    partial = None
                if partial is not None:
                    if partial["status"] in {"running", "queued"}:
                        raise ValueError("Existing diagnosis is still active")
                    await save_run(partial, payload["active_case_id"], payload["active_arm"])

            if body.kind == "review":
                sid = body.session_ids[0]
                source = target.sessions.get(sid)
                evaluator = CloudOpsEvaluator(benchmark_root)
                reference = evaluator.reference(source["config"]["case_id"])
                result = await review_diagnosis(
                    target,
                    model,
                    CloudOpsEnvironment(
                        benchmark_root, source["config"]["case_id"], source["query"]
                    ),
                    sid,
                    {"component": reference["fault_object"], "fault_type": reference["root_cause"]},
                    timeout=body.config.timeout,
                )
            elif body.kind == "evolve":
                result = {
                    "versions": await EvolutionEngine(target).propose(model, sorted(inputs)),
                    "active": False,
                }
            elif body.kind == "validate":
                markdown = version["markdown"]

                async def compare(case, override):
                    return await diagnose(
                        case, "candidate" if override == markdown else "baseline", override
                    )

                result = await validate_candidate(
                    EvolutionEngine(target),
                    body.version,
                    splits,
                    compare,
                    confirmation_ids=body.confirmation_ids,
                )
            else:
                for case in body.case_ids:
                    for mode in body.modes:
                        await diagnose(case, mode, mode=mode)
                result = {"summary": aggregate(rows)}
            payload.update(result=result, active_session_id=None)
            if body.kind in {"review", "evolve"}:
                payload["learning_sessions"] = learning_sessions()
            jobs.put(jid, "completed", payload)

        async def guarded():
            try:
                if body.backend == "real":
                    async with LLMClient(settings) as model:
                        await execute(model)
                else:
                    await execute(MockModel())
            except asyncio.CancelledError:
                jobs.put(jid, "cancelled", {**payload, "error": "cancelled"})
                raise
            except Exception as exc:  # noqa: BLE001 - 保留已有结果，不输出模型/网络异常中的凭据。
                jobs.put(
                    jid,
                    "failed",
                    {
                        **payload,
                        "error": "workflow_failed",
                        "error_details": payload.get("provider_error") or model_error_details(exc),
                        "auto_retry": False,
                    },
                )
            finally:
                if body.kind in {"review", "evolve"}:
                    saved = jobs.get(jid)
                    jobs.put(
                        jid,
                        saved["status"],
                        {
                            **{
                                k: v
                                for k, v in saved.items()
                                if k not in {"id", "status", "created"}
                            },
                            "learning_sessions": learning_sessions(),
                        },
                    )
                tasks.pop(jid, None)

        tasks[jid] = asyncio.create_task(guarded())
        return {"id": jid}

    @app.post("/api/jobs", status_code=202)
    async def start_job(body: WorkflowRequest):
        return await launch(body)

    @app.post("/api/jobs/{job_id}/resume", status_code=202)
    async def resume_job(job_id: str):
        saved = job(job_id)
        if saved["status"] not in {"failed", "cancelled", "interrupted"} or saved["kind"] not in {
            "benchmark",
            "validate",
        }:
            raise HTTPException(
                409, "只允许继续已停止的批量实验/验证；已执行步骤（含失败）不会重跑。"
            )
        return await launch(WorkflowRequest.model_validate(saved["request"]), existing=saved)

    @app.get("/api/jobs/{job_id}/sessions/{sid}")
    async def inspect_job_session(job_id: str, sid: str):
        saved = job(job_id)
        known = {r["session_id"] for r in saved.get("rows", [])} | {saved.get("active_session_id")}
        if sid not in known:
            raise HTTPException(404, "Session does not belong to this workflow")
        path = Path(saved["database"]).resolve()
        if path != service.db.resolve() and not path.is_relative_to(project_results.resolve()):
            raise HTTPException(403, "Invalid workflow database")
        result = await asyncio.to_thread(read_session, path, sid)
        scored = next(
            (r["evaluation"] for r in saved.get("rows", []) if r["session_id"] == sid), None
        )
        if scored is not None:
            result["session"]["evaluation"] = scored
        return result

    return jobs
