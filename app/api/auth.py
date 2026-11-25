"""认证接口：注册 / 登录 / 当前用户 / 自助改密 / 公开配置。"""

import logging

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.config import settings
from app.core.rate_limit_redis import limiter
from app.core.response import ApiResponse, success
from app.db.session import get_db
from app.models.user import User
from app.schemas.auth import (
    AuthConfigOut,
    ChangePasswordRequest,
    LoginRequest,
    RegisterRequest,
    TokenResponse,
)
from app.schemas.user import UserOut
from app.services import auth_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["认证"])


def _client_ip(request: Request) -> str:
    """取客户端 IP（优先反代首跳 X-Forwarded-For，否则直连 client.host）。"""
    xff = (request.headers.get("x-forwarded-for") or "").strip()
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


@router.get("/config", response_model=ApiResponse[AuthConfigOut], summary="公开的认证配置")
def auth_config():
    """登录页需要知道的事（**无需登录**）。

    目前只有一项：自助注册开没开 —— 据此决定显示还是隐藏"注册"入口。
    不放这个接口的话，前端只能"先显示、点了再报错"，那是一种更差的体验。

    ⚠️ 这里只放**不含敏感信息**的开关。别顺手把 JWT 有效期、管理员用户名
    之类的塞进来 —— 这是个匿名可访问的端点。
    """
    return success({"allow_register": settings.AUTH_ALLOW_REGISTER})


@router.post("/register", summary="用户注册")
def register(payload: RegisterRequest, request: Request, db: Session = Depends(get_db)):
    """注册成功直接返回用户信息（不含密码），不自动登录。

    ⚠️ 受 `AUTH_ALLOW_REGISTER` 门控（默认关，见 config）并按 IP 限流防刷。
    """
    limiter.check_ip("register", _client_ip(request), settings.RATE_LIMIT_LOGIN_IP_PER_MINUTE)
    user = auth_service.register(db, payload)
    return success(UserOut.model_validate(user).model_dump(mode="json"), "注册成功")


@router.post("/login", summary="用户登录")
def login(payload: LoginRequest, request: Request, db: Session = Depends(get_db)):
    """登录成功返回 JWT，带 IP 限流 + 账号连续失败锁定防爆破。"""
    limiter.check_ip("login", _client_ip(request), settings.RATE_LIMIT_LOGIN_IP_PER_MINUTE)
    token = auth_service.login(db, payload)
    return success(token.model_dump(), "登录成功")


@router.get("/me", summary="获取当前登录用户")
def me(current_user: User = Depends(get_current_user)):
    """需要带上有效 token 才能访问。"""
    return success(UserOut.model_validate(current_user).model_dump(mode="json"))


@router.post(
    "/change-password",
    response_model=ApiResponse[TokenResponse],
    summary="当前用户自助修改密码",
)
def change_password(
    payload: ChangePasswordRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """修改密码后旧设备已签发的 token 立即失效，并返回本次会话的新 token。"""
    token = auth_service.change_password(
        db, current_user, payload.old_password, payload.new_password
    )
    return success(token.model_dump(), "密码已修改，旧登录态已失效")
