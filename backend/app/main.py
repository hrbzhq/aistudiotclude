"""FastAPI 应用入口。

启动：uvicorn app.main:app --host 0.0.0.0 --port 8080
前端静态资源由同进程托管，访问 http://localhost:8080/ 即可使用。
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select

from .api import auth as auth_api
from .api import history, knowledge, project, system, tender, template
from .config import ensure_dirs, settings
from .db import SessionLocal, init_db
from .deps import require_user
from .models import User
from .services import auth as auth_service
from .services.template import ensure_default_template

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"


def bootstrap_admin() -> None:
    """首次启动时创建管理员账号。

    密码优先取 ADMIN_INITIAL_PASSWORD；未配置则随机生成并打印一次。
    随机密码只在这一刻可见，之后无法找回，只能由管理员重置。
    """
    with SessionLocal() as db:
        if db.scalar(select(User).limit(1)) is not None:
            return

        password = settings.admin_initial_password or auth_service.generate_password()
        admin = User(
            username=settings.admin_username.strip() or "admin",
            display_name="系统管理员",
            password_hash=auth_service.hash_password(password),
            role="admin",
            is_active=True,
            must_change_password=not bool(settings.admin_initial_password),
        )
        db.add(admin)
        db.commit()

        logger.warning("=" * 62)
        logger.warning("已创建初始管理员账号，请登录后立即修改密码")
        logger.warning("  用户名: %s", admin.username)
        if settings.admin_initial_password:
            logger.warning("  密码  : 来自 ADMIN_INITIAL_PASSWORD 配置")
        else:
            logger.warning("  密码  : %s", password)
            logger.warning("  （该密码只显示这一次，请立即记录）")
        logger.warning("=" * 62)


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_dirs()
    init_db()
    # 内置导出模板缺失时首次启动自动生成
    default_template = ensure_default_template()
    bootstrap_admin()
    logger.info("数据目录: %s", settings.data_dir.resolve())
    logger.info("默认导出模板: %s", default_template.name)
    logger.info("模型服务: %s (chat=%s, embed=%s)", settings.llm_base_url, settings.llm_model, settings.llm_embed_model)
    logger.info("认证: %s", "已启用" if settings.auth_enabled else "已关闭（仅限调试）")
    yield


app = FastAPI(
    title=settings.app_name,
    description=(
        "面向企业投标场景的私有化 AI 标书生成系统。\n\n"
        "工作流：招标文件解析 → 目录规划 → 章节生成 → AI 改写 → 合规校验 → Word 导出\n\n"
        "除 /api/auth/login 与 /api/ping 外，所有接口都需要 Bearer 令牌。"
    ),
    version="0.2.0",
    lifespan=lifespan,
)


@app.get("/api/ping", tags=["系统"], summary="存活探针（无需登录）")
def ping() -> dict:
    """给容器 healthcheck / 负载均衡探活用，不暴露任何内部信息。"""
    return {"ok": True}


# 认证路由本身包含公开的登录接口，所以不挂全局依赖；
# 其余业务路由统一要求已登录，写操作再由 require_user 按角色拦截。
app.include_router(auth_api.router)
for router in (system.router, knowledge.router, tender.router, template.router, history.router, project.router):
    app.include_router(router, dependencies=[Depends(require_user)])

if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(FRONTEND_DIR / "index.html")
