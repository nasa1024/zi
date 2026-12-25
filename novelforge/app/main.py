"""zi FastAPI app 装配（§8.1）。

基址：http://127.0.0.1:8787
前缀：/v1
"""

from __future__ import annotations

import os as _os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .api.admin import router as admin_router
from .api.agent import router as agent_router
from .api.autopilot import router as autopilot_router
from .api.catalogs import router as catalogs_router
from .api.cold_start import router as cold_start_router
from .api.craft import router as craft_router
from .api.export import router as export_router
from .api.governance import router as governance_router
from .api.memory import router as memory_router
from .api.orchestrator import router as orchestrator_router
from .api.planning import router as planning_router
from .api.projects import router as projects_router
from .api.reference import router as reference_router
from .api.sessions import router as sessions_router
from .api.summaries import router as summaries_router
from .api.volumes import router as volumes_router
from .api.writing_profiles import router as writing_profiles_router
from .deps import get_registry
from .security import _BYPASS_PATHS, check_api_key


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 启动：初始化项目注册表
    get_registry()
    yield
    # 关闭：nothing to cleanup


app = FastAPI(
    title="zi",
    version="0.3.0",
    description="AI 网文写作引擎 REST API（MVP3）",
    lifespan=lifespan,
)


@app.middleware("http")
async def api_key_middleware(request: Request, call_next):
    """Bearer / X-API-Key 认证中间件（§11）。"""
    # OPTIONS 预检（CORS）与豁免路径直接放行
    if request.method == "OPTIONS" or request.url.path in _BYPASS_PATHS:
        return await call_next(request)
    auth = request.headers.get("Authorization")
    x_key = request.headers.get("X-API-Key")
    if not check_api_key(auth, x_key):
        return JSONResponse(
            status_code=401,
            content={"error": {"code": "unauthorized", "message": "API key 无效或缺失"}},
        )
    return await call_next(request)


# CORS：允许 Vite 前端（dev :5173 / preview :4173）跨源调用。
# 在 api_key 中间件之后注册 → CORS 处于最外层，预检与错误响应都会带 CORS 头。
# 生产可经 NOVELFORGE_CORS_ORIGINS（逗号分隔）覆盖。
_cors_env = _os.environ.get("NOVELFORGE_CORS_ORIGINS")
_cors_origins = (
    [o.strip() for o in _cors_env.split(",") if o.strip()]
    if _cors_env
    else [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:4173",
        "http://127.0.0.1:4173",
    ]
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)


# 统一错误格式
@app.exception_handler(404)
async def not_found(request, exc):
    return JSONResponse(
        status_code=404, content={"error": {"code": "not_found", "message": str(exc.detail)}}
    )


@app.exception_handler(409)
async def conflict(request, exc):
    detail = exc.detail
    if isinstance(detail, dict):
        message = str(detail.get("message") or "资源已被并发更新")
        code = str(detail.get("code") or "conflict")
        params = detail.get("params") if isinstance(detail.get("params"), dict) else {}
        details = {
            key: value for key, value in detail.items() if key not in {"message", "code", "params"}
        }
    else:
        message = str(detail)
        code = "conflict"
        params = {}
        details = {}
    return JSONResponse(
        status_code=409,
        content={
            "error": {
                "code": code,
                "message": message,
                "params": params,
                "details": details,
            }
        },
    )


_ECHO_LIMIT = 200


@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    """保持 FastAPI 默认的 422 结构，但不回显大段输入。

    默认处理器把每个错误项的 ``input`` 原样带回：参考书上传一旦校验失败，
    整本书（可达数 MB）会被回传给浏览器。长字符串截断，对象/数组等容器整项去掉。
    """
    errors = []
    for item in exc.errors():
        item = dict(item)
        value = item.get("input")
        if isinstance(value, str):
            if len(value) > _ECHO_LIMIT:
                item["input"] = value[:_ECHO_LIMIT] + "…"
        elif value is not None and not isinstance(value, (int, float)):
            item.pop("input", None)
        errors.append(item)
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})


# 挂载路由（/v1 前缀）
PREFIX = "/v1"
app.include_router(projects_router, prefix=PREFIX)
app.include_router(memory_router, prefix=PREFIX)
app.include_router(governance_router, prefix=PREFIX)
app.include_router(orchestrator_router, prefix=PREFIX)
app.include_router(autopilot_router, prefix=PREFIX)
app.include_router(volumes_router, prefix=PREFIX)
app.include_router(cold_start_router, prefix=PREFIX)
app.include_router(craft_router, prefix=PREFIX)
app.include_router(sessions_router, prefix=PREFIX)
app.include_router(admin_router, prefix=PREFIX)
app.include_router(summaries_router, prefix=PREFIX)
app.include_router(agent_router, prefix=PREFIX)
app.include_router(planning_router, prefix=PREFIX)
app.include_router(catalogs_router, prefix=PREFIX)
app.include_router(writing_profiles_router, prefix=PREFIX)
app.include_router(reference_router, prefix=PREFIX)
app.include_router(export_router, prefix=PREFIX)


@app.get("/health")
def health():
    return {"status": "ok", "version": "0.3.0"}
