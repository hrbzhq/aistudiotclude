"""大模型适配层。

只依赖 OpenAI 兼容协议（/chat/completions、/embeddings），
因此内网 vLLM / Ollama / Xinference / 公司自建网关都能直接接入，
换模型只需改 .env 里的 LLM_BASE_URL / LLM_MODEL。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

import httpx

from ..config import settings

logger = logging.getLogger(__name__)

_client: httpx.Client | None = None


class LLMError(RuntimeError):
    pass


def _get_client() -> httpx.Client:
    global _client
    if _client is None:
        _client = httpx.Client(
            base_url=settings.llm_base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {settings.llm_api_key}"},
            timeout=httpx.Timeout(settings.llm_timeout, connect=15.0),
        )
    return _client


def chat(
    messages: list[dict[str, Any]],
    *,
    temperature: float | None = None,
    max_tokens: int | None = None,
    stop: list[str] | None = None,
    model: str | None = None,
    timeout: int | None = None,
) -> str:
    """普通对话补全，返回文本。

    messages 的 content 允许是字符串，也允许是 OpenAI 多模态数组
    （OCR 走视觉模型时会传 image_url）。
    """
    payload: dict[str, Any] = {
        "model": model or settings.llm_model,
        "messages": messages,
        "temperature": settings.llm_temperature if temperature is None else temperature,
        "max_tokens": settings.llm_max_tokens if max_tokens is None else max_tokens,
        "stream": False,
    }
    if stop:
        payload["stop"] = stop

    try:
        resp = _get_client().post(
            "/chat/completions",
            json=payload,
            **({"timeout": timeout} if timeout else {}),
        )
    except httpx.HTTPError as exc:  # 网络层失败
        raise LLMError(f"无法连接模型服务 {settings.llm_base_url}: {exc}") from exc

    if resp.status_code != 200:
        raise LLMError(f"模型服务返回 {resp.status_code}: {resp.text[:500]}")

    data = resp.json()
    try:
        choice = data["choices"][0]
    except (KeyError, IndexError) as exc:
        raise LLMError(f"模型返回结构异常: {str(data)[:500]}") from exc

    content = choice.get("message", {}).get("content") or ""
    # 部分推理模型会把内容放在 reasoning_content 之外的字段，这里只取 content
    if not content.strip():
        raise LLMError(f"模型返回空内容，finish_reason={choice.get('finish_reason')}")
    return content.strip()


_JSON_BLOCK = re.compile(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", re.S)


def _extract_json(text: str) -> Any:
    """从模型输出中稳健地抠出 JSON，兼容 ```json 包裹与前后废话。"""
    text = text.strip()

    match = _JSON_BLOCK.search(text)
    if match:
        text = match.group(1)

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # 退化为括号配对扫描
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        if start < 0:
            continue
        depth = 0
        in_str = False
        escape = False
        for idx in range(start, len(text)):
            ch = text[idx]
            if in_str:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == opener:
                depth += 1
            elif ch == closer:
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start : idx + 1])
                    except json.JSONDecodeError:
                        break
    raise LLMError(f"模型输出无法解析为 JSON，前 300 字符: {text[:300]}")


def chat_json(
    system: str,
    user: str,
    *,
    retries: int = 1,
    temperature: float | None = 0.1,
    max_tokens: int | None = None,
) -> Any:
    """要求模型输出 JSON 并自动解析，失败时追加纠正提示重试一次。"""
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    last_error: Exception | None = None

    for attempt in range(retries + 1):
        raw = chat(messages, temperature=temperature, max_tokens=max_tokens)
        try:
            parsed = _extract_json(raw)
            if not isinstance(parsed, (dict, list)):
                raise LLMError("JSON 根节点不是对象或数组")
            return parsed
        except LLMError as exc:
            last_error = exc
            logger.warning("JSON 解析失败（第 %s 次）: %s", attempt + 1, exc)
            if attempt < retries:
                messages = messages + [
                    {"role": "assistant", "content": raw[:2000]},
                    {
                        "role": "user",
                        "content": (
                            "你上一条输出不是合法 JSON。请只输出一个合法的 JSON，"
                            "不要包含任何解释文字、不要使用 Markdown 代码块。"
                        ),
                    },
                ]

    raise LLMError(f"模型未能返回合法 JSON: {last_error}")


def embed(texts: list[str], batch_size: int = 16) -> list[list[float]]:
    """批量向量化，按 batch 分批提交避免超出服务限制。"""
    if not texts:
        return []

    vectors: list[list[float]] = []
    client = _get_client()

    for start in range(0, len(texts), batch_size):
        batch = texts[start : start + batch_size]
        payload = {"model": settings.llm_embed_model, "input": batch}
        try:
            resp = client.post("/embeddings", json=payload)
        except httpx.HTTPError as exc:
            raise LLMError(f"无法连接向量化服务: {exc}") from exc

        if resp.status_code != 200:
            raise LLMError(f"向量化服务返回 {resp.status_code}: {resp.text[:500]}")

        data = resp.json()
        try:
            items = sorted(data["data"], key=lambda x: x.get("index", 0))
            vectors.extend([item["embedding"] for item in items])
        except (KeyError, TypeError) as exc:
            raise LLMError(f"向量化返回结构异常: {str(data)[:300]}") from exc

    return vectors


def health() -> dict[str, Any]:
    """探测模型服务可用性，供 /api/system/health 使用。"""
    info: dict[str, Any] = {
        "base_url": settings.llm_base_url,
        "model": settings.llm_model,
        "embed_model": settings.llm_embed_model,
        "chat_ok": False,
        "embed_ok": False,
    }
    try:
        chat([{"role": "user", "content": "回复 OK"}], max_tokens=8)
        info["chat_ok"] = True
    except LLMError as exc:
        info["chat_error"] = str(exc)[:300]

    try:
        vecs = embed(["测试"])
        if vecs:
            info["embed_ok"] = True
            info["embed_dim"] = len(vecs[0])
    except LLMError as exc:
        info["embed_error"] = str(exc)[:300]

    return info
