"""本地 PaddleOCR 提供方。

依赖（见 backend/requirements-ocr.txt）：
    pip install paddlepaddle paddleocr opencv-python-headless

注意：
- PaddleOCR 首次加载需要几秒到十几秒，这里做进程级单例缓存
- 2.x 与 3.x 的 ocr() 返回结构不同，用递归收集「(文本, 置信度)」的方式兼容
- 招投标扫描件多为表格，按 y 坐标排序还原阅读顺序
"""

from __future__ import annotations

import logging

from .base import OCRProvider, OCRError

logger = logging.getLogger(__name__)


class PaddleOCRProvider(OCRProvider):
    name = "paddle"

    _engine = None
    _engine_error: str | None = None

    def available(self) -> tuple[bool, str]:
        try:
            import paddleocr  # noqa: F401
        except ImportError:
            return False, (
                "未安装 PaddleOCR。执行 pip install -r backend/requirements-ocr.txt 后重启服务"
            )
        return True, "ok"

    def _get_engine(self):
        cls = type(self)
        if cls._engine is not None:
            return cls._engine
        if cls._engine_error:
            raise OCRError(cls._engine_error)

        try:
            from paddleocr import PaddleOCR

            from ...config import settings

            cls._engine = PaddleOCR(
                use_angle_cls=True,
                lang=settings.ocr_lang,
                show_log=False,
            )
        except Exception as exc:  # 加载失败通常是缺少系统库或模型下载失败
            cls._engine_error = f"PaddleOCR 初始化失败: {exc}"
            raise OCRError(cls._engine_error) from exc

        logger.info("PaddleOCR 引擎已加载")
        return cls._engine

    def recognize(self, png: bytes, page_no: int) -> str:
        try:
            import cv2
            import numpy as np
        except ImportError as exc:
            raise OCRError("PaddleOCR 缺少 opencv-python-headless 依赖") from exc

        engine = self._get_engine()
        image = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            raise OCRError(f"第 {page_no} 页图片解码失败")

        try:
            raw = engine.ocr(image, cls=True)
        except TypeError:
            # 3.x 去掉了 cls 参数
            raw = engine.ocr(image)

        lines = _collect_lines(raw)
        if not lines:
            logger.warning("第 %s 页 PaddleOCR 未识别出文字", page_no)
            return ""

        # 按识别框的左上角 y 坐标排序，尽量还原阅读顺序
        lines.sort(key=lambda item: (round(item[0]), item[1]))
        return "\n".join(text for _, _, text in lines)


def _collect_lines(node) -> list[tuple[float, float, str]]:
    """递归从 PaddleOCR 各种版本返回结构中收集 (y, x, 文本)。"""
    found: list[tuple[float, float, str]] = []

    if isinstance(node, (list, tuple)):
        # 2.x 形态：[[ [4点坐标], (文本, 置信度) ], ...]
        if (
            len(node) == 2
            and isinstance(node[1], (list, tuple))
            and len(node[1]) >= 1
            and isinstance(node[1][0], str)
        ):
            box = node[0]
            text = node[1][0].strip()
            if text:
                y, x = _box_origin(box)
                found.append((y, x, text))
            return found

        for child in node:
            found.extend(_collect_lines(child))

    return found


def _box_origin(box) -> tuple[float, float]:
    """取识别框左上角坐标；结构异常时回退到 (0, 0)。"""
    try:
        first = box[0]
        return float(first[1]), float(first[0])
    except (TypeError, IndexError, ValueError):
        return 0.0, 0.0
