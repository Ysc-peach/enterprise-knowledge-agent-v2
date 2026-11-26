"""可插拔认证提供者协议（AuthProvider，M3 SSO 预留）。

将认证动作抽象为协议：
  - `LocalPasswordProvider`（当前默认生产实现）：校验本地 bcrypt `password_hash`；
  - 未来接入企业 OIDC / 企微 / 飞书 / LDAP 时，只需实现同一 `AuthProvider` 协议并
    通过 `user_identities(provider, external_subject)` 映射到内部 `User`（允许 `password_hash=NULL`）。
"""

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from sqlalchemy.orm import Session

from app.core.security import verify_password
from app.models.user import User
from app.repositories import user_repository


@dataclass(frozen=True)
class AuthContext:
    """认证凭据载体（不同 provider 按需取用对应字段）。"""

    username: str | None = None
    password: str | None = None
    external_subject: str | None = None
    provider: str = "local"


@runtime_checkable
class AuthProvider(Protocol):
    provider_name: str

    def authenticate(self, db: Session, ctx: AuthContext) -> User | None:
        """校验凭据并返回命中的 User；凭据不合法返回 None（由上层统一抛 401）。"""
        ...


class LocalPasswordProvider:
    """内置用户名 + bcrypt 密码认证提供者。"""

    provider_name = "local"

    def authenticate(self, db: Session, ctx: AuthContext) -> User | None:
        if not ctx.username or not ctx.password:
            return None
        user = user_repository.get_by_username(db, ctx.username)
        if user is None or not user.password_hash:
            return None
        if not verify_password(ctx.password, user.password_hash):
            return None
        return user


default_auth_provider: AuthProvider = LocalPasswordProvider()
