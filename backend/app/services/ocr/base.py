"""OCR 提供方抽象。

两种实现共享同一接口，由 config.ocr_provider 选择：
- paddle: 本地 PaddleOCR，中文精度最好，依赖较重
- vlm:    内网视觉大模型，零额外依赖，复用已有 OpenAI 兼容网关

约定：recognize() 只负责「把一张页面图片转成文字」，
是否该走 OCR、走哪个提供方、失败如何降级，都由 parser 层决策。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

logger = logging.getLogger(__name__)


class OCRError(RuntimeError):
    pass


@dataclass
class OCRPageResult:
    page_no: int
    text: str
    provider: str


class OCRProvider:
    """OCR 提供方基类。"""

    name = "base"

    def available(self) -> tuple[bool, str]:
        """返回 (是否可用, 原因说明)。用于启动自检与报错提示。"""
        raise NotImplementedError

    def recognize(self, png: bytes, page_no: int) -> str:
        """识别单页图片，返回纯文本。失败应抛 OCRError。"""
        raise NotImplementedError
