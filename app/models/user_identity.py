"""外部身份映射表（SSO / OIDC / 企微 / 飞书 / LDAP 预留，M3 迁移）。

与 `AuthProvider` 协议配套：本地密码账号无需此表记录；
外部身份提供商登录时通过 `(provider, external_subject)` 唯一映射到内部 `users.id`。
"""

from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class UserIdentity(Base):
    """用户外部身份绑定记录。"""

    __tablename__ = "user_identities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
        comment="绑定的系统用户",
    )
    provider: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="身份源标识（如 oidc / wecom / feishu / ldap）"
    )
    external_subject: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="身份源侧唯一主体 ID（sub / userid）"
    )
    external_email: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="身份源侧邮箱快照"
    )
    meta: Mapped[dict | None] = mapped_column(
        JSON, nullable=True, comment="扩展属性（部门编码、工号等）"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("provider", "external_subject", name="uq_identity_provider_sub"),
    )

    def __repr__(self) -> str:
        return (
            f"<UserIdentity user={self.user_id} provider={self.provider!r} "
            f"sub={self.external_subject!r}>"
        )
