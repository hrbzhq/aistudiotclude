"""内网视觉模型 OCR 提供方。

复用已有的 OpenAI 兼容网关（LLM_BASE_URL），只要部署了多模态模型
（Qwen2.5-VL / InternVL / MiniCPM-V 等）即可使用，无需额外依赖。

优势：中文表格还原质量通常优于传统 OCR，且能理解版面语义。
代价：每页一次模型调用，速度与显存占用都明显高于 PaddleOCR。

提示词刻意强调「逐字转写、不许总结、不许补全」——
视觉模型默认倾向概括，而招标文件里一个星号、一个百分号都不能改。
"""

from __future__ import annotations

import base64
import logging

from ...config import settings
from .. import llm
from .base import OCRProvider, OCRError

logger = logging.getLogger(__name__)

_SYSTEM = """你是一台高精度的文档扫描仪，唯一任务是把图片中的文字原样转写为文本。

铁律：
1. 逐字转写，一个字都不能改、不能漏、不能补。禁止总结、禁止改写、禁止纠错。
2. 保留原文的序号、标点、符号，尤其是 ★ ▲ * ★※ 必须原样保留。
3. 表格用 Markdown 表格输出，保持行列对应关系。
4. 印章内文字、手写批注、页眉页脚也要转写。
5. 空白页或纯图片无文字时，只输出空字符串。
6. 直接输出转写结果，不要写「以下是识别内容」这类引导语。"""

_PROMPT = "请把这张扫描页的全部文字逐字转写出来。"


class VLMOCRProvider(OCRProvider):
    name = "vlm"

    def available(self) -> tuple[bool, str]:
        if not settings.llm_base_url:
            return False, "未配置 LLM_BASE_URL，无法调用视觉模型"
        return True, "ok"

    def recognize(self, png: bytes, page_no: int) -> str:
        payload = base64.b64encode(png).decode("ascii")
        model = settings.ocr_vlm_model or settings.llm_model

        messages = [
            {"role": "system", "content": _SYSTEM},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": _PROMPT},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{payload}"},
                    },
                ],
            },
        ]

        try:
            text = llm.chat(messages, model=model, temperature=0.0, timeout=settings.ocr_vlm_timeout)
        except llm.LLMError as exc:
            raise OCRError(f"第 {page_no} 页视觉模型识别失败: {exc}") from exc

        text = text.strip()
        if text in {"（无文字）", "(无文字)", "空", "无"}:
            return ""
        return text
