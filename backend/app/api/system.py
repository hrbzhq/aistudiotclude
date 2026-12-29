"""系统 API：健康检查（含模型服务连通性探测）。"""

from __future__ import annotations

from fastapi import APIRouter

from ..config import settings
from ..services import llm

router = APIRouter(prefix="/api/system", tags=["系统"])


@router.get("/health", summary="健康检查")
def health(probe_model: bool = False) -> dict:
    """probe_model=true 时会真实调用一次模型，用于部署后连通性验证。"""
    info: dict = {
        "app": settings.app_name,
        "llm_base_url": settings.llm_base_url,
        "llm_model": settings.llm_model,
        "llm_embed_model": settings.llm_embed_model,
    }
    if probe_model:
        info["model"] = llm.health()
    return info
