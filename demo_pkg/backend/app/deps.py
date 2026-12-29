"""认证依赖：从请求中解析当前用户，并按角色与请求方法做权限判定。

权限模型刻意保持粗粒度：
- 读（GET/HEAD/OPTIONS）：任何已登录用户
- 写（POST/PATCH/PUT/DELETE）：admin 与 editor
- 用户管理：仅 admin

这样只需一个依赖挂到所有业务路由上，不必逐个端点标注，漏标的概率最低。
"""

from __future__ import annotations

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from .config import settings
from .db import get_db
from .models import User
from .services import auth

bearer_scheme = HTTPBearer(auto_error=False)

READ_METHODS = {"GET", "HEAD", "OPTIONS"}


def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    if not settings.auth_enabled:
        # 仅供本地调试：关闭认证时用一个虚拟管理员顶替
        return User(id=0, username="anonymous", display_name="调试模式", role="admin", is_active=True)

    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="未登录或登录已失效",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        payload = auth.decode_token(credentials.credentials)
    except auth.TokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    user = db.get(User, int(payload.get("sub", 0)))
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail="账号不存在或已被停用")

    # 角色可能被管理员改过，以数据库为准而不是令牌里的旧值
    if user.role != payload.get("role"):
        payload["role"] = user.role

    return user


def require_user(
    request: Request,
    user: User = Depends(get_current_user),
) -> User:
    """登录即可访问；写操作额外要求 editor 及以上。"""
    if request.method not in READ_METHODS and user.role not in auth.WRITE_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"当前角色（{user.role}）为只读，无权执行该操作",
        )
    return user


def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="该操作仅限管理员")
    return user
