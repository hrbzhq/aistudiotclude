"""认证与用户管理 API。"""

from __future__ import annotations

import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..deps import get_current_user, require_admin
from ..models import User
from ..schemas import LoginRequest, PasswordChange, TokenOut, UserCreate, UserOut, UserUpdate
from ..services import auth

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["认证"])


@router.post("/login", response_model=TokenOut, summary="登录")
def login(payload: LoginRequest, db: Session = Depends(get_db)) -> TokenOut:
    user = db.scalar(select(User).where(User.username == payload.username.strip()))

    # 统一错误信息，避免暴露"用户名是否存在"
    if user is None or not auth.verify_password(payload.password, user.password_hash):
        logger.warning("登录失败: %s", payload.username)
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="账号已被停用，请联系管理员")

    user.last_login_at = datetime.now()
    db.commit()
    db.refresh(user)

    token = auth.create_token(user.id, user.username, user.role)
    logger.info("登录成功: %s（%s）", user.username, user.role)
    return TokenOut(
        access_token=token,
        expires_in=settings.auth_token_ttl_minutes * 60,
        user=UserOut.model_validate(user),
    )


@router.get("/me", response_model=UserOut, summary="当前用户")
def me(user: User = Depends(get_current_user)) -> UserOut:
    return UserOut.model_validate(user)


@router.post("/password", response_model=UserOut, summary="修改自己的密码")
def change_password(
    payload: PasswordChange,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UserOut:
    db_user = db.get(User, user.id)
    if db_user is None:
        raise HTTPException(status_code=401, detail="账号不存在")
    if not auth.verify_password(payload.old_password, db_user.password_hash):
        raise HTTPException(status_code=400, detail="原密码不正确")
    if payload.old_password == payload.new_password:
        raise HTTPException(status_code=400, detail="新密码不能与原密码相同")

    db_user.password_hash = auth.hash_password(payload.new_password)
    db_user.must_change_password = False
    db.commit()
    db.refresh(db_user)
    logger.info("用户 %s 修改了密码", db_user.username)
    return UserOut.model_validate(db_user)


# --------------------------------------------------------------------------
# 用户管理（仅管理员）
# --------------------------------------------------------------------------
@router.get("/users", response_model=list[UserOut], summary="用户列表")
def list_users(_: User = Depends(require_admin), db: Session = Depends(get_db)) -> list[UserOut]:
    users = db.scalars(select(User).order_by(User.id)).all()
    return [UserOut.model_validate(u) for u in users]


@router.post("/users", response_model=UserOut, summary="新建用户")
def create_user(
    payload: UserCreate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> UserOut:
    username = payload.username.strip()
    if db.scalar(select(User).where(User.username == username)) is not None:
        raise HTTPException(status_code=400, detail=f"用户名 {username} 已存在")

    try:
        role = auth.validate_role(payload.role)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    user = User(
        username=username,
        display_name=payload.display_name.strip() or username,
        password_hash=auth.hash_password(payload.password),
        role=role,
        is_active=True,
        must_change_password=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    logger.info("管理员 %s 创建用户 %s（%s）", admin.username, username, role)
    return UserOut.model_validate(user)


@router.patch("/users/{user_id}", response_model=UserOut, summary="修改用户")
def update_user(
    user_id: int,
    payload: UserUpdate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> UserOut:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")

    if payload.display_name is not None:
        user.display_name = payload.display_name.strip()
    if payload.role is not None:
        try:
            user.role = auth.validate_role(payload.role)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if payload.is_active is not None:
        if user.id == admin.id and not payload.is_active:
            raise HTTPException(status_code=400, detail="不能停用自己的账号")
        user.is_active = payload.is_active
    if payload.password:
        user.password_hash = auth.hash_password(payload.password)
        user.must_change_password = True

    # 防止把最后一个管理员降级或停用，导致无人可管理
    if user.role != "admin" or not user.is_active:
        remaining = db.scalars(
            select(User).where(User.role == "admin", User.is_active.is_(True), User.id != user.id)
        ).all()
        if not remaining:
            raise HTTPException(status_code=400, detail="系统至少需要保留一个启用状态的管理员")

    db.commit()
    db.refresh(user)
    logger.info("管理员 %s 修改了用户 %s", admin.username, user.username)
    return UserOut.model_validate(user)


@router.delete("/users/{user_id}", summary="删除用户")
def delete_user(
    user_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    if user.id == admin.id:
        raise HTTPException(status_code=400, detail="不能删除自己的账号")

    if user.role == "admin":
        remaining = db.scalars(
            select(User).where(User.role == "admin", User.is_active.is_(True), User.id != user.id)
        ).all()
        if not remaining:
            raise HTTPException(status_code=400, detail="系统至少需要保留一个管理员")

    db.delete(user)
    db.commit()
    logger.info("管理员 %s 删除了用户 %s", admin.username, user.username)
    return {"deleted": user_id}
