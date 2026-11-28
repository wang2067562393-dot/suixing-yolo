"""随行上报 —— 后端服务入口。

启动：
    python run.py
    或  uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
    python run.py --https    # 手机「自动定位」演示（详见 tools/make_cert.py）

接口文档（现场演示可直接投屏）：
    http://127.0.0.1:8000/docs
调试取证页（不装微信开发者工具也能验证后端）：
    http://127.0.0.1:8000/debug
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.config import ensure_dirs, settings
from app.models import HealthResponse
from app.pipeline import PipelineError
from app.rag import get_kb
from app.routers import report as report_router
from app.store import get_store

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("suixingweishi")

ensure_dirs()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动横幅 + 配置自检。配置错了要在启动时就喊出来，而不是等第一次上报失败。"""
    kb = get_kb()
    logger.info("=" * 62)
    logger.info("随行上报后端已启动  v%s", __version__)
    logger.info("运行模式   : %s", settings.mode_label)
    logger.info("知识库     : %d 条问题类型（适配地区：%s）", len(kb.issues), kb.region or "未设置")
    logger.info("逆地理编码 : %s", settings.geocode_label)
    logger.info("受理平台   : %s", settings.accept_platform_url)
    logger.info("接口文档   : %s://127.0.0.1:%d/docs", settings.scheme, settings.port)
    logger.info("调试取证页 : %s://127.0.0.1:%d/debug", settings.scheme, settings.port)
    logger.info("=" * 62)

    if settings.is_mock:
        logger.warning(
            "当前为离线样例模式，识别结果来自内置样例而非真实大模型。"
            "如需真实调用，请在 .env 中设置 APP_MODE=live 与 DASHSCOPE_API_KEY"
        )
    yield


app = FastAPI(
    title="随行上报 · 市政设施与道路问题随手报",
    description=(
        "基于多模态大模型的市政设施/道路问题智能上报应用后端。\n\n"
        "链路：拍照取证 → 多模态识别 → 规范文本生成 → 提交受理 → 反馈"
    ),
    version=__version__,
    lifespan=lifespan,
)

# 小程序 / H5 调试页跨域访问
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # 演示环境放开；正式部署需收敛到具体域名
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 取证图片静态托管
app.mount("/uploads", StaticFiles(directory=str(settings.upload_dir)), name="uploads")

app.include_router(report_router.router)


@app.exception_handler(PipelineError)
async def _pipeline_error_handler(request: Request, exc: PipelineError) -> JSONResponse:
    """把链路异常翻译成可读的 502，而不是 500 堆栈。"""
    logger.error("链路异常：%s", exc)
    return JSONResponse(status_code=502, content={"ok": False, "message": str(exc)})


@app.get("/api/health", response_model=HealthResponse, tags=["系统"], summary="健康检查")
async def health() -> HealthResponse:
    kb = get_kb()
    return HealthResponse(
        ok=True,
        mode=settings.mode_label,
        model=settings.model,
        issues_loaded=len(kb.issues),
        reports_stored=get_store().count(),
    )


@app.get("/", tags=["系统"], include_in_schema=False)
async def index() -> JSONResponse:
    return JSONResponse(
        {
            "service": "随行上报 · 市政设施与道路问题随手报",
            "version": __version__,
            "mode": settings.mode_label,
            "docs": "/docs",
            "debug_page": "/debug",
            "endpoints": {
                "上传取证并识别": "POST /api/report/analyze",
                "提交至受理平台": "POST /api/report/{report_id}/submit",
                "上报记录列表": "GET /api/report/list",
                "逆地理编码": "GET /api/geocode/reverse?latitude=&longitude=",
                "问题检索": "GET /api/issues/search?q=",
                "运行统计": "GET /api/stats",
            },
        }
    )


# --------------------------------------------------------------------------
# 调试取证页：手机浏览器直接打开即可走完整个流程，
# 不依赖微信开发者工具，是排查"问题出在前端还是后端"的最快路径。
# --------------------------------------------------------------------------
@app.get("/debug", tags=["系统"], include_in_schema=False)
async def debug_page():
    from fastapi.responses import HTMLResponse

    from app.debug_page import DEBUG_HTML

    # no-store 是必需的，不是优化：这页是**排查工具**，改了代码就该立刻看到。
    # 不给缓存头时浏览器会启发式缓存，于是改完前端刷新还是旧页面——
    # 人会以为是修复没生效，转头去查后端，白绕一大圈。实测踩过。
    # 页面只有十几 KB 且是本机访问，每次重取的代价可以忽略。
    return HTMLResponse(
        DEBUG_HTML,
        headers={"Cache-Control": "no-store, must-revalidate"},
    )
