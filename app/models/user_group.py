"""组织部门 / 用户组 RBAC 表模型（M3 迁移）。

三张表共同构成「部门/组 → 知识库权限」的批量授权体系：
  1. `user_groups`                 — 部门/用户组（支持可选 parent_id 树形层级）
  2. `user_group_members`          — 组成员关系（group_id, user_id 唯一）
  3. `knowledge_base_group_grants` — 知识库按组授权（knowledge_base_id, group_id 唯一）

权限合并规则（全部收敛在 `knowledge_service` 单一权威入口）：
  - 个人授权与所有所属组授权取最高权限档位（admin > write > read）；
  - 从组移出成员或撤销组授权后，下次请求即时生效，且三层撤权压制自动覆盖。
"""

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class UserGroup(Base):
    """组织部门 / 用户组。"""

    __tablename__ = "user_groups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(
        String(64), unique=True, index=True, nullable=False, comment="部门/用户组名称"
    )
    code: Mapped[str] = mapped_column(
        String(64), unique=True, index=True, nullable=False, comment="唯一编码（如 finance / rd_platform）"
    )
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("user_groups.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
        comment="上级部门 ID（可选，用于树形组织架构）",
    )
    description: Mapped[str | None] = mapped_column(
        String(255), nullable=True, comment="部门/用户组说明"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now(), nullable=False
    )

    def __repr__(self) -> str:
        return f"<UserGroup id={self.id} code={self.code!r} name={self.name!r}>"


class UserGroupMember(Base):
    """用户组成员关系表。"""

    __tablename__ = "user_group_members"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    group_id: Mapped[int] = mapped_column(
        ForeignKey("user_groups.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
        comment="所属部门/用户组",
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
        comment="成员用户",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("group_id", "user_id", name="uq_group_member"),
    )

    def __repr__(self) -> str:
        return f"<UserGroupMember group={self.group_id} user={self.user_id}>"


class KnowledgeBaseGroupGrant(Base):
    """知识库按部门/用户组授权表。"""

    __tablename__ = "knowledge_base_group_grants"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    knowledge_base_id: Mapped[int] = mapped_column(
        ForeignKey("knowledge_bases.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
        comment="被授权的知识库",
    )
    group_id: Mapped[int] = mapped_column(
        ForeignKey("user_groups.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
        comment="获得授权的用户组",
    )
    permission: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="read / write / admin"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("knowledge_base_id", "group_id", name="uq_kb_group_grant"),
    )

    def __repr__(self) -> str:
        return (
            f"<KnowledgeBaseGroupGrant kb={self.knowledge_base_id} "
            f"group={self.group_id} perm={self.permission}>"
        )
