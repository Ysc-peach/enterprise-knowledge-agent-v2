"""v22 groups rbac and identities

Revision ID: f3c4d5e6f7a8
Revises: f2b3c4d5e6f7
Create Date: 2026-11-26 10:40:00.000000

M3 迁移：新建 user_groups / user_group_members / knowledge_base_group_grants / user_identities，
并将 users.password_hash 放宽为 nullable=True（为外部 SSO 身份源预留）。
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f3c4d5e6f7a8"
down_revision: Union[str, Sequence[str], None] = "f2b3c4d5e6f7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "user_groups",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False, comment="部门/用户组名称"),
        sa.Column("code", sa.String(length=64), nullable=False, comment="唯一编码（如 finance / rd_platform）"),
        sa.Column("parent_id", sa.Integer(), nullable=True, comment="上级部门 ID（可选，用于树形组织架构）"),
        sa.Column("description", sa.String(length=255), nullable=True, comment="部门/用户组说明"),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["parent_id"], ["user_groups.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_user_groups_name", "user_groups", ["name"], unique=True)
    op.create_index("ix_user_groups_code", "user_groups", ["code"], unique=True)
    op.create_index("ix_user_groups_parent_id", "user_groups", ["parent_id"], unique=False)

    op.create_table(
        "user_group_members",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("group_id", sa.Integer(), nullable=False, comment="所属部门/用户组"),
        sa.Column("user_id", sa.Integer(), nullable=False, comment="成员用户"),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["group_id"], ["user_groups.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("group_id", "user_id", name="uq_group_member"),
    )
    op.create_index("ix_user_group_members_group_id", "user_group_members", ["group_id"], unique=False)
    op.create_index("ix_user_group_members_user_id", "user_group_members", ["user_id"], unique=False)

    op.create_table(
        "knowledge_base_group_grants",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("knowledge_base_id", sa.Integer(), nullable=False, comment="被授权的知识库"),
        sa.Column("group_id", sa.Integer(), nullable=False, comment="获得授权的用户组"),
        sa.Column("permission", sa.String(length=16), nullable=False, comment="read / write / admin"),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["knowledge_base_id"], ["knowledge_bases.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["group_id"], ["user_groups.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("knowledge_base_id", "group_id", name="uq_kb_group_grant"),
    )
    op.create_index(
        "ix_knowledge_base_group_grants_knowledge_base_id",
        "knowledge_base_group_grants",
        ["knowledge_base_id"],
        unique=False,
    )
    op.create_index(
        "ix_knowledge_base_group_grants_group_id",
        "knowledge_base_group_grants",
        ["group_id"],
        unique=False,
    )

    op.create_table(
        "user_identities",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False, comment="绑定的系统用户"),
        sa.Column("provider", sa.String(length=32), nullable=False, comment="身份源标识（如 oidc / wecom / feishu / ldap）"),
        sa.Column("external_subject", sa.String(length=128), nullable=False, comment="身份源侧唯一主体 ID（sub / userid）"),
        sa.Column("external_email", sa.String(length=128), nullable=True, comment="身份源侧邮箱快照"),
        sa.Column("meta", sa.JSON(), nullable=True, comment="扩展属性（部门编码、工号等）"),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider", "external_subject", name="uq_identity_provider_sub"),
    )
    op.create_index("ix_user_identities_user_id", "user_identities", ["user_id"], unique=False)

    with op.batch_alter_table("users") as batch_op:
        batch_op.alter_column(
            "password_hash",
            existing_type=sa.String(length=128),
            nullable=True,
            comment="bcrypt 哈希（外部 SSO 账号可为 NULL）",
        )


def downgrade() -> None:
    with op.batch_alter_table("users") as batch_op:
        batch_op.alter_column(
            "password_hash",
            existing_type=sa.String(length=128),
            nullable=False,
            comment="bcrypt 哈希",
        )
    op.drop_index("ix_user_identities_user_id", table_name="user_identities")
    op.drop_table("user_identities")
    op.drop_index("ix_knowledge_base_group_grants_group_id", table_name="knowledge_base_group_grants")
    op.drop_index("ix_knowledge_base_group_grants_knowledge_base_id", table_name="knowledge_base_group_grants")
    op.drop_table("knowledge_base_group_grants")
    op.drop_index("ix_user_group_members_user_id", table_name="user_group_members")
    op.drop_index("ix_user_group_members_group_id", table_name="user_group_members")
    op.drop_table("user_group_members")
    op.drop_index("ix_user_groups_parent_id", table_name="user_groups")
    op.drop_index("ix_user_groups_code", table_name="user_groups")
    op.drop_index("ix_user_groups_name", table_name="user_groups")
    op.drop_table("user_groups")
