"""本地单用户 API；默认只允许 Mock，真实调用需服务端显式启用。"""

import asyncio
import json
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from opspilot.environments.cloudops import CloudOpsEnvironment
from opspilot.environments.mock import MockEnvironment
from opspilot.evaluation.catalog import case_catalog
from opspilot.harness.llm.client import LLMClient
from opspilot.harness.mock_model import MockModel
from opspilot.orchestration.service import DiagnosisService, RunConfig


class StartRequest(BaseModel):
    query: str = Field(default=MockEnvironment.query, min_length=1, max_length=10000)
    config: RunConfig = Field(default_factory=RunConfig)
    backend: str = "mock"
    environment: str = "mock"


def create_app(db="results/opspilot.sqlite3", *, allow_real=False, benchmark_root=None):
    service = DiagnosisService(db)
    tasks = {}

    @asynccontextmanager
    async def lifespan(app):
        for row in service.sessions.list():
            if row["status"] in {"running", "queued"}:
                service.sessions.put(row["id"], "interrupted", {**row, "error": "server_restarted"})
        yield
        for task in tasks.values():
            task.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)

    app = FastAPI(title="OpsPilot", lifespan=lifespan)
    app.state.service = service

    def get_session(sid):
        try:
            return service.sessions.get(sid)
        except KeyError as exc:
            raise HTTPException(404, "Session not found") from exc

    @app.get("/api/capabilities")
    async def capabilities():
        return {"allow_real": allow_real, "cloudops": benchmark_root is not None}

    @lru_cache(maxsize=1)
    def catalog():
        return case_catalog(benchmark_root) if benchmark_root else []

    @app.get("/api/cases")
    async def cases(
        system: str = "",
        category: str = "",
        q: str = "",
        offset: int = Query(0, ge=0),
        limit: int = Query(12, ge=1, le=100),
    ):
        rows = await asyncio.to_thread(catalog)
        filtered = [
            row
            for row in rows
            if (not system or row["system"] == system)
            and (not category or row["category"] == category)
            and (not q or q.casefold() in " ".join(row.values()).casefold())
        ]
        return {
            "items": filtered[offset : offset + limit],
            "total": len(filtered),
            "dataset_total": len(rows),
            "systems": sorted({row["system"] for row in rows}),
            "categories": sorted(
                {row["category"] for row in rows if not system or row["system"] == system}
            ),
        }

    @app.get("/api/environment")
    async def environment_info(kind: str = "mock", case_id: str = ""):
        if kind == "mock":
            env = MockEnvironment()
            return {
                "name": "合成诊断环境",
                "source": "内置静态观测，不随故障描述改变",
                "static": True,
                "namespace": "演示空间",
                "services": ["checkout", "database"],
                "tools": list(env.registry().names()),
                "case": None,
                "files": [],
            }
        if kind != "cloudops" or not benchmark_root:
            raise HTTPException(422, "Benchmark environment not configured")
        rows = await asyncio.to_thread(catalog)
        case = next((row for row in rows if row["case_id"] == case_id), None)
        if case is None:
            raise HTTPException(404, "Case not found")
        env = CloudOpsEnvironment(benchmark_root, case_id, case["query"])
        registry = await asyncio.to_thread(env.registry)
        files = [
            name
            for name in [
                "tool_cache.json",
                "raw_data/k8s_states.json",
                "raw_data/logs.json",
                "raw_data/metrics.csv",
                "raw_data/alert.json",
            ]
            if (env.case / name).is_file()
        ]
        return {
            "name": "Cloud-OpsBench 故障快照",
            "source": "本地官方离线快照 / Python 工具适配",
            "static": True,
            "namespace": case["namespace"],
            "services": [],
            "tools": list(registry.names()),
            "case": case,
            "files": files,
        }

    @app.get("/api/sessions")
    async def sessions():
        return service.sessions.list()

    @app.get("/api/sessions/{sid}")
    async def session(sid: str):
        return get_session(sid)

    @app.post("/api/sessions", status_code=202)
    async def start(body: StartRequest):
        if body.backend not in {"mock", "real"} or body.environment not in {"mock", "cloudops"}:
            raise HTTPException(422, "Unknown backend/environment")
        if body.backend == "real" and not allow_real:
            raise HTTPException(403, "Real API disabled by server")
        if body.environment == "cloudops" and (not benchmark_root or body.backend != "real"):
            raise HTTPException(422, "CloudOps requires configured root and real backend")
        try:
            environment = (
                MockEnvironment()
                if body.environment == "mock"
                else CloudOpsEnvironment(benchmark_root, body.config.case_id, body.query)
            )
            environment.query = body.query
            # 配置错误在创建后台任务前报告，不输出 ValidationError 的输入值。
            if body.backend == "real":
                from opspilot.config import Settings

                settings = Settings()
        except (ValueError, OSError) as exc:
            raise HTTPException(422, "Invalid environment/model configuration") from exc
        sid = uuid4().hex
        service.sessions.put(
            sid, "queued", {"query": body.query, "config": body.config.model_dump(mode="json")}
        )

        async def execute():
            try:
                if body.backend == "real":
                    async with LLMClient(settings) as model:
                        await service.run(model, environment, body.config, session_id=sid)
                else:
                    await service.run(MockModel(), environment, body.config, session_id=sid)
            except asyncio.CancelledError:
                row = get_session(sid)
                service.sessions.put(sid, "cancelled", row)
                raise
            except Exception:  # noqa: BLE001 - 后台失败必须成为可查询的终态。
                row = get_session(sid)
                service.sessions.put(sid, "failed", {**row, "error": "background_failure"})
            finally:
                tasks.pop(sid, None)

        tasks[sid] = asyncio.create_task(execute())
        return {"id": sid}

    @app.post("/api/sessions/{sid}/cancel")
    async def cancel(sid: str):
        get_session(sid)
        if sid in tasks:
            tasks[sid].cancel()
            await asyncio.gather(tasks[sid], return_exceptions=True)
        return get_session(sid)

    @app.get("/api/sessions/{sid}/events")
    async def events(sid: str):
        get_session(sid)
        return service.events.session_events(sid)

    @app.get("/api/sessions/{sid}/stream")
    async def stream(sid: str, request: Request):
        get_session(sid)
        try:
            cursor = int(request.headers.get("last-event-id", "0"))
        except ValueError as exc:
            raise HTTPException(400, "Invalid Last-Event-ID") from exc

        async def generate():
            nonlocal cursor
            while not await request.is_disconnected():
                for event in service.events.session_events(sid):
                    if event["id"] > cursor:
                        cursor = event["id"]
                        yield f"id: {cursor}\nevent: trace\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
                row = get_session(sid)
                if row["status"] not in {"running", "queued"}:
                    yield f"event: done\ndata: {json.dumps(row, ensure_ascii=False)}\n\n"
                    return
                yield ": heartbeat\n\n"
                await asyncio.sleep(0.3)

        return StreamingResponse(
            generate(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
        )

    @app.get("/api/skills")
    async def skills():
        return {"versions": service.skills.versions(), "active": service.skills.active()}

    @app.post("/api/skills/{version}/rollback")
    async def rollback(version: int):
        try:
            service.skills.rollback(version)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"active": service.skills.active()}

    frontend = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if frontend.is_dir():
        app.mount("/", StaticFiles(directory=frontend, html=True), name="frontend")
    return app
