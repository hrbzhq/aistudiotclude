"""认证基础件：密码哈希、JWT 签发与校验、密钥管理。

刻意不引入 PyJWT / passlib：私有化环境里依赖越少越好，
HS256 + pbkdf2 用标准库就够，也便于安全审计时逐行读懂。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from pathlib import Path

from ..config import settings

logger = logging.getLogger(__name__)

PBKDF2_ROUNDS = 200_000
_SALT_BYTES = 16


# --------------------------------------------------------------------------
# 密钥
# --------------------------------------------------------------------------
_secret_cache: str | None = None


def get_secret() -> str:
    """优先用配置里的密钥；否则首次运行时生成并落盘到 data/.secret_key。

    落盘是为了重启后已签发的令牌仍然有效，避免每次重启都要重新登录。
    """
    global _secret_cache
    if _secret_cache:
        return _secret_cache

    if settings.auth_secret:
        _secret_cache = settings.auth_secret
        return _secret_cache

    path: Path = settings.data_dir / ".secret_key"
    if path.exists():
        _secret_cache = path.read_text(encoding="utf-8").strip()
        return _secret_cache

    path.parent.mkdir(parents=True, exist_ok=True)
    generated = secrets.token_urlsafe(48)
    path.write_text(generated, encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    logger.warning("未配置 AUTH_SECRET，已自动生成密钥并保存到 %s", path)
    _secret_cache = generated
    return _secret_cache


# --------------------------------------------------------------------------
# 密码
# --------------------------------------------------------------------------
def hash_password(password: str) -> str:
    """返回 pbkdf2_sha256$轮数$盐$摘要，盐每次随机。"""
    salt = secrets.token_bytes(_SALT_BYTES)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ROUNDS)
    return f"pbkdf2_sha256${PBKDF2_ROUNDS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, rounds, salt_hex, digest_hex = stored.split("$")
        if algorithm != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(rounds)
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest.hex(), digest_hex)


def generate_password(length: int = 16) -> str:
    """生成便于人工抄写的随机密码（去掉易混淆字符）。"""
    alphabet = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(length))


# --------------------------------------------------------------------------
# JWT（HS256）
# --------------------------------------------------------------------------
def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def _sign(message: str) -> str:
    signature = hmac.new(get_secret().encode("utf-8"), message.encode("ascii"), hashlib.sha256)
    return _b64encode(signature.digest())


def create_token(user_id: int, username: str, role: str, ttl_minutes: int | None = None) -> str:
    now = int(time.time())
    ttl = (ttl_minutes if ttl_minutes is not None else settings.auth_token_ttl_minutes) * 60
    payload = {
        "sub": user_id,
        "username": username,
        "role": role,
        "iat": now,
        "exp": now + ttl,
    }
    header = {"alg": "HS256", "typ": "JWT"}
    signing_input = f"{_b64encode(json.dumps(header, separators=(',', ':')).encode())}." \
                    f"{_b64encode(json.dumps(payload, separators=(',', ':')).encode())}"
    return f"{signing_input}.{_sign(signing_input)}"


class TokenError(Exception):
    """令牌无效、过期或被篡改。"""


def decode_token(token: str) -> dict:
    try:
        header_b64, payload_b64, signature = token.split(".")
    except ValueError as exc:
        raise TokenError("令牌格式不正确") from exc

    expected = _sign(f"{header_b64}.{payload_b64}")
    # 定长比较，避免时序侧信道
    if not hmac.compare_digest(signature, expected):
        raise TokenError("令牌签名校验失败")

    try:
        payload = json.loads(_b64decode(payload_b64))
    except (ValueError, json.JSONDecodeError) as exc:
        raise TokenError("令牌内容无法解析") from exc

    if int(payload.get("exp", 0)) < int(time.time()):
        raise TokenError("登录已过期，请重新登录")
    return payload


# --------------------------------------------------------------------------
# 角色
# --------------------------------------------------------------------------
ROLES = ("admin", "editor", "viewer")
WRITE_ROLES = ("admin", "editor")


def validate_role(role: str) -> str:
    if role not in ROLES:
        raise ValueError(f"未知角色 {role}，可选：{'/'.join(ROLES)}")
    return role
