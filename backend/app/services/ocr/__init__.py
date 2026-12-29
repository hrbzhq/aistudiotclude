"""OCR 提供方注册与选择。"""

from __future__ import annotations

import logging

from ...config import settings
from .base import OCRError, OCRPageResult, OCRProvider

logger = logging.getLogger(__name__)

_cached: OCRProvider | None = None
_resolved = False


def _build(name: str) -> OCRProvider:
    if name == "paddle":
        from .paddle_provider import PaddleOCRProvider

        return PaddleOCRProvider()
    if name == "vlm":
        from .vlm_provider import VLMOCRProvider

        return VLMOCRProvider()
    raise OCRError(f"未知的 OCR 提供方: {name}（可选 auto / paddle / vlm / none）")


def get_provider(force_refresh: bool = False) -> OCRProvider | None:
    """按配置返回可用提供方；返回 None 表示 OCR 关闭或不可用。

    auto 模式的选择顺序：paddle → vlm。
    结果进程内缓存，避免每次解析都重新探测依赖。
    """
    global _cached, _resolved

    if _resolved and not force_refresh:
        return _cached

    _resolved = True
    _cached = None

    configured = (settings.ocr_provider or "auto").strip().lower()
    if configured == "none":
        logger.info("OCR 已关闭（OCR_PROVIDER=none）")
        return None

    candidates = [configured] if configured in {"paddle", "vlm"} else ["paddle", "vlm"]

    for name in candidates:
        try:
            provider = _build(name)
        except OCRError as exc:
            logger.warning("OCR 提供方 %s 构建失败: %s", name, exc)
            continue

        ok, reason = provider.available()
        if ok:
            _cached = provider
            logger.info("OCR 提供方已启用: %s", provider.name)
            return _cached

        logger.warning("OCR 提供方 %s 不可用: %s", name, reason)

    logger.warning("没有可用的 OCR 提供方，扫描页将无法识别")
    return None


def describe() -> dict:
    """供健康检查使用：当前配置与实际生效的提供方。"""
    provider = get_provider()
    return {
        "configured": settings.ocr_provider,
        "active": provider.name if provider else None,
        "dpi": settings.ocr_dpi,
        "min_chars_per_page": settings.ocr_min_chars_per_page,
        "max_pages": settings.ocr_max_pages,
        "vlm_model": settings.ocr_vlm_model or settings.llm_model,
    }


__all__ = ["OCRError", "OCRPageResult", "OCRProvider", "describe", "get_provider"]
