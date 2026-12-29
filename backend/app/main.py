"""FastAPI 应用入口。

启动：uvicorn app.main:app --host 0.0.0.0 --port 8080
前端静态资源由同进程托管，访问 http://localhost:8080/ 即可使用。
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .api import history, knowledge, project, system, tender, template
from .config import ensure_dirs, settings
from .db import init_db
from .services.template import ensure_default_template

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_dirs()
    init_db()
    # 内置导出模板缺失时首次启动自动生成
    default_template = ensure_default_template()
    logger.info("数据目录: %s", settings.data_dir.resolve())
    logger.info("默认导出模板: %s", default_template.name)
    logger.info("模型服务: %s (chat=%s, embed=%s)", settings.llm_base_url, settings.llm_model, settings.llm_embed_model)
    yield


app = FastAPI(
    title=settings.app_name,
    description=(
        "面向企业投标场景的私有化 AI 标书生成系统。\n\n"
        "工作流：招标文件解析 → 目录规划 → 章节生成 → AI 改写 → 合规校验 → Word 导出"
    ),
    version="0.1.0",
    lifespan=lifespan,
)

app.include_router(system.router)
app.include_router(knowledge.router)
app.include_router(tender.router)
app.include_router(template.router)
app.include_router(history.router)
app.include_router(project.router)

if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(FRONTEND_DIR / "index.html")
