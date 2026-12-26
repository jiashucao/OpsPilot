"""网页手动触发批量评测，复用核心服务；所有付费动作均由明确POST启动。"""

import asyncio
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from opspilot.config import Settings
from opspilot.environments.cloudops import CloudOpsEnvironment
from opspilot.environments.mock import MockEnvironment
from opspilot.evaluation.cloudops import CloudOpsEvaluator
from opspilot.evolution.skills import SkillLoader
from opspilot.harness.errors import model_error_details
from opspilot.harness.llm.client import LLMClient
from opspilot.harness.mock_model import MockModel
from opspilot.harness.timeouts import TimeoutSeconds
from opspilot.orchestration.service import Mode, RunConfig
from opspilot.persistence.jobs import JobStore


class ModelOptions(BaseModel):
    timeout: TimeoutSeconds = None
    max_retries: int = Field(default=0, ge=0, le=10)
    max_output_tokens: int | None = Field(default=None, gt=0)

    def settings(self):
        return {
            "llm_timeout": self.timeout,
            "llm_max_retries": self.max_retries,
            "llm_max_output_tokens": self.max_output_tokens,
        }


class WorkflowRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["benchmark"]
    backend: Literal["mock", "real"] = "mock"
    case_ids: list[str] = Field(default_factory=list)
    modes: list[Literal["single", "fixed", "dynamic", "feedback"]] = ["dynamic"]
    config: RunConfig = Field(default_factory=lambda: RunConfig(split="validation"))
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
    loader = SkillLoader(service.skills_dir)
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

    async def launch(body: WorkflowRequest, existing=None):
        if body.backend == "real" and not allow_real:
            raise HTTPException(403, "Real API disabled by server")
        if (
            not body.case_ids
            or len(set(body.case_ids)) != len(body.case_ids)
            or not body.modes
            or len(set(body.modes)) != len(body.modes)
        ):
            raise HTTPException(422, "案例与模式必须非空且不重复。")
        if body.config.split == "demo":
            raise HTTPException(422, "批量实验请显式指定积累、验证或最终测试用途。")
        jid = existing["id"] if existing else "job-" + uuid4().hex
        target = service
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

        async def execute(model):
            jobs.put(jid, "running", payload)
            rows = list(payload.get("rows", []))

            async def diagnose(case, arm, mode):
                cached = next((r for r in rows if r["case_id"] == case and r["arm"] == arm), None)
                if cached is not None:
                    return cached
                if workflow_fingerprint(target) != payload["source_hash"]:
                    raise ValueError("Frozen code/Skill changed")
                config = body.config.model_copy(
                    update={
                        "mode": Mode(mode),
                        "case_id": case,
                        "split": body.config.split,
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
                        "planned": len(body.case_ids) * len(body.modes),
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

            for case in body.case_ids:
                for mode in body.modes:
                    await diagnose(case, mode, mode=mode)
            payload.update(result={"summary": aggregate(rows)}, active_session_id=None)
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
                tasks.pop(jid, None)

        tasks[jid] = asyncio.create_task(guarded())
        return {"id": jid}

    @app.post("/api/jobs", status_code=202)
    async def start_job(body: WorkflowRequest):
        return await launch(body)

    @app.post("/api/jobs/{job_id}/resume", status_code=202)
    async def resume_job(job_id: str):
        saved = job(job_id)
        if (
            saved["status"] not in {"failed", "cancelled", "interrupted"}
            or saved["kind"] != "benchmark"
        ):
            raise HTTPException(409, "只允许继续已停止的批量实验；已执行步骤（含失败）不会重跑。")
        try:
            request = WorkflowRequest.model_validate(saved["request"])
        except ValueError:
            raise HTTPException(409, "历史任务配置已不受支持；保留原记录，不能续跑。") from None
        return await launch(request, existing=saved)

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
