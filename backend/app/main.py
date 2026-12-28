from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError

from backend.app.agent.runtime import Runtime
from backend.app.api.business import router as business_router
from backend.app.api.health import readiness
from backend.app.api.knowledge import router as knowledge_router
from backend.app.api.recommendations import router as recommendation_router
from backend.app.api.runs import router as runs_router
from backend.app.core.settings import Settings
from backend.app.db.session import make_engine
from backend.app.knowledge import services as knowledge_services


def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings or Settings()

    @asynccontextmanager
    async def lifespan(app):
        engine = make_engine(config)
        app.state.engine = engine
        app.state.settings = config
        knowledge_services.attach(app.state)
        app.state.agent_runtime = Runtime(app)
        await app.state.agent_runtime.open()
        yield
        await app.state.agent_runtime.close()
        await knowledge_services.close(app.state)
        await engine.dispose()

    app = FastAPI(
        title="ChargePilot",
        version="0.1.0",
        lifespan=lifespan,
        description="Public charging history, simulated business and a bounded LangGraph agent.",
        docs_url="/api/docs" if config.app_env != "production" else None,
        openapi_url="/api/openapi.json" if config.app_env != "production" else None,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.cors_origins,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "Authorization", "Idempotency-Key", "Last-Event-ID"],
    )
    app.include_router(business_router)
    app.include_router(runs_router)
    app.include_router(knowledge_router)
    app.include_router(recommendation_router)

    @app.exception_handler(IntegrityError)
    async def constraint_error(request, exc):
        return JSONResponse({"detail": {"code": "DATABASE_CONFLICT"}}, status_code=409)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        return JSONResponse(
            {
                "detail": {
                    "code": "VALIDATION_ERROR",
                    "fields": [".".join(map(str, e["loc"])) for e in exc.errors()],
                }
            },
            status_code=422,
        )

    @app.get("/api/health/live")
    async def live():
        return {"status": "alive", "service": "chargepilot-api", "stage": "S4"}

    @app.get("/api/health/ready")
    async def ready(request: Request):
        result = await readiness(config, request.app.state.engine)
        return JSONResponse(result, status_code=200 if result["status"] == "ready" else 503)

    @app.get("/api/meta")
    async def meta():
        return {
            "name": "ChargePilot",
            "version": "0.1.0",
            "stage": "S4 + local RAG / benchmark",
            "mode": "public_history_and_simulated_business",
            "simulation_only": True,
            "storage": "postgresql"
            if config.database_url.get_secret_value().startswith("postgresql")
            else "sqlite_smoke",
            "model": config.llm_model,
            "llm_configured": config.llm_configured,
            "capabilities": [
                {"name": "服务健康检查", "stage": "S0", "available": True},
                {
                    "name": "原生 Agent Loop",
                    "stage": "S0",
                    "available": False,
                    "note": "独立 CLI 实验，尚未接入产品",
                },
                {"name": "站点与模拟账单", "stage": "S1", "available": True},
                {"name": "Agent 流式规划", "stage": "S2", "available": True},
                {"name": "审批与故障恢复", "stage": "S3", "available": True},
                {"name": "Memory 与 Context", "stage": "S4", "available": config.memory_enabled},
                {"name": "Hybrid RAG", "stage": "S5", "available": config.rag_enabled},
                {"name": "MCP / Skills / 专家子图", "stage": "S5", "available": False},
                {"name": "业务 Benchmark 与 SQL Trace", "stage": "S6", "available": True},
                {"name": "正式中间件验收与外部监控", "stage": "S6", "available": False},
            ],
        }

    return app


app = create_app()
