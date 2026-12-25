"""本地单用户 API；默认只允许 Mock，真实调用需服务端显式启用。"""

import asyncio
import hashlib
import json
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from opspilot.api.mcp_config import MCPEnvironment, MCPSettings, install_mcp_configuration
from opspilot.api.workflows import ModelOptions, install_workflows
from opspilot.environments.cloudops import CloudOpsEnvironment
from opspilot.environments.mock import MockEnvironment
from opspilot.environments.taxonomy import NORMALIZATION_VERSION
from opspilot.evaluation.catalog import case_catalog
from opspilot.evaluation.cloudops import CloudOpsEvaluator
from opspilot.evolution.skills import SkillLoader
from opspilot.harness.llm.client import LLMClient
from opspilot.harness.mcp import HTTPMCPConnection
from opspilot.harness.mock_model import MockModel
from opspilot.harness.tools import ToolRegistry
from opspilot.orchestration.service import DiagnosisService, RunConfig
from opspilot.persistence.evaluations import EvaluationStore


class StartRequest(BaseModel):
    query: str = Field(default=MockEnvironment.query, min_length=1, max_length=10000)
    config: RunConfig = Field(default_factory=RunConfig)
    backend: str = "mock"
    environment: str = "mock"
    model_options: ModelOptions = Field(default_factory=ModelOptions)


def create_app(db="results/opspilot.sqlite3", *, allow_real=False, benchmark_root=None):
    service = DiagnosisService(db)
    evaluations = EvaluationStore(db)
    mcp_settings = MCPSettings(db)
    tasks = {}
    evaluation_locks = {}

    @asynccontextmanager
    async def lifespan(app):
        for row in service.sessions.list():
            if row["status"] in {"running", "queued"}:
                service.sessions.put(row["id"], "interrupted", {**row, "error": "server_restarted"})
        app.state.jobs.interrupt_pending()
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

    async def evaluated_session(sid, *, force=False):
        row = get_session(sid)
        if row["status"] in {"running", "queued"}:
            if force:
                raise HTTPException(409, "Diagnosis must finish before evaluation")
            return row
        if row.get("environment") != "CloudOpsEnvironment":
            return {
                **row,
                "evaluation": {"status": "not_applicable", "reason": "no_benchmark_reference"},
            }
        if not benchmark_root:
            return {
                **row,
                "evaluation": {"status": "unavailable", "error": "benchmark_not_configured"},
            }
        lock = evaluation_locks.setdefault(sid, asyncio.Lock())
        async with lock:
            row = get_session(sid)
            digest = hashlib.sha256(
                json.dumps(
                    {
                        "case_id": row["config"]["case_id"],
                        "status": row["status"],
                        "report": row.get("report"),
                        "scoring_version": NORMALIZATION_VERSION,
                    },
                    sort_keys=True,
                    ensure_ascii=False,
                ).encode()
            ).hexdigest()
            evaluation = None if force else evaluations.latest(sid, digest)
            if evaluation is None:
                try:
                    evaluation = await asyncio.to_thread(
                        CloudOpsEvaluator(benchmark_root).evaluate,
                        row["config"]["case_id"],
                        row.get("report"),
                        service.events.session_events(sid),
                    )
                except Exception:  # noqa: BLE001 - 本地评分失败独立于诊断，且不输出底层异常。
                    evaluation = {
                        "status": "unavailable",
                        "error": "benchmark_evaluation_unavailable",
                    }
                evaluation = evaluations.append(sid, digest, evaluation)
            return {**row, "evaluation": evaluation}

    @app.get("/api/capabilities")
    async def capabilities():
        return {
            "allow_real": allow_real,
            "cloudops": benchmark_root is not None,
            "runtime": "langchain-langgraph",
            "features": {
                "evaluation": True,
                "review": False,
                "evolution": False,
                "validation": False,
                "benchmark": True,
                "debug": True,
                "mcp": True,
            },
        }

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
        if kind == "mcp":
            config = mcp_settings.get()
            return {
                "name": "本机MCP诊断服务",
                "source": config.get("url") or "未配置，请在页面输入本机/mcp地址",
                "namespace": "MCP环境",
                "services": [],
                "tools": config.get("tools", []),
                "case": None,
                "files": [],
            }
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
        # 历史列表仅取已保存评分，不批量重算全部案例。
        rows = service.sessions.list()
        for row in rows:
            digest = hashlib.sha256(
                json.dumps(
                    {
                        "case_id": row["config"].get("case_id"),
                        "status": row["status"],
                        "report": row.get("report"),
                        "scoring_version": NORMALIZATION_VERSION,
                    },
                    sort_keys=True,
                    ensure_ascii=False,
                ).encode()
            ).hexdigest()
            cached = evaluations.latest(row["id"], digest)
            if cached is not None:
                row["evaluation"] = cached
        return rows

    @app.get("/api/sessions/{sid}")
    async def session(sid: str):
        return await evaluated_session(sid)

    @app.post("/api/sessions/{sid}/evaluate")
    async def evaluate(sid: str):
        # 只读快照和本地评分，不调用模型、不重跑诊断。
        return await evaluated_session(sid, force=True)

    @app.post("/api/sessions", status_code=202)
    async def start(body: StartRequest):
        if body.backend not in {"mock", "real"} or body.environment not in {
            "mock",
            "cloudops",
            "mcp",
        }:
            raise HTTPException(422, "Unknown backend/environment")
        if body.backend == "real" and not allow_real:
            raise HTTPException(403, "Real API disabled by server")
        if body.environment == "cloudops" and (not benchmark_root or body.backend != "real"):
            raise HTTPException(422, "CloudOps requires configured root and real backend")
        mcp_url = mcp_settings.get()["url"]
        if body.environment == "mcp" and (not mcp_url or body.backend != "real"):
            raise HTTPException(422, "MCP需要先在前端配置本机服务并选择真实模型。")
        try:
            environment = (
                None
                if body.environment == "mcp"
                else (
                    MockEnvironment()
                    if body.environment == "mock"
                    else CloudOpsEnvironment(benchmark_root, body.config.case_id, body.query)
                )
            )
            if environment is not None:
                environment.query = body.query
            # 配置错误在创建后台任务前报告，不输出 ValidationError 的输入值。
            if body.backend == "real":
                from opspilot.config import Settings

                settings = Settings().model_copy(update=body.model_options.settings())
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
                        if body.environment == "mcp":
                            async with HTTPMCPConnection(mcp_url) as connection:
                                registry = ToolRegistry()
                                await connection.register(registry, prefix="", read_only=True)
                                if not registry.names():
                                    raise ValueError("No read-only diagnostic tools")
                                await service.run(
                                    model,
                                    MCPEnvironment(body.query, registry),
                                    body.config,
                                    session_id=sid,
                                )
                        else:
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
                if get_session(sid)["status"] not in {"running", "queued"}:
                    try:
                        await evaluated_session(sid)
                    except Exception:  # noqa: BLE001, S110 - 不因评分存储异常改写原诊断终态。
                        pass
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
                    row = await evaluated_session(sid)
                    yield f"event: done\ndata: {json.dumps(row, ensure_ascii=False)}\n\n"
                    return
                yield ": heartbeat\n\n"
                await asyncio.sleep(0.3)

        return StreamingResponse(
            generate(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
        )

    @app.get("/api/skills")
    async def skills():
        loader = SkillLoader(service.skills_dir)
        return {
            "effective": [
                {**meta, "markdown": loader.load(meta["name"])} for meta in loader.catalog()
            ],
        }

    install_mcp_configuration(app, mcp_settings)
    install_workflows(app, service, tasks, allow_real=allow_real, benchmark_root=benchmark_root)

    @app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def unknown_api(path: str):
        # 未注册的 API 不交给前端静态目录，已移除入口明确返回 404。
        raise HTTPException(404, "API endpoint not found")

    frontend = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if frontend.is_dir():
        app.mount("/", StaticFiles(directory=frontend, html=True), name="frontend")
    return app
