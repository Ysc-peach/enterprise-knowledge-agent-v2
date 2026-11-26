"""组织部门 / 用户组与按组授权的数据访问层（只 flush，不 commit）。"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.knowledge_base_member import PERMISSION_LEVEL
from app.models.user import User
from app.models.user_group import (
    KnowledgeBaseGroupGrant,
    UserGroup,
    UserGroupMember,
)


def list_all_groups(db: Session) -> list[UserGroup]:
    return list(db.scalars(select(UserGroup).order_by(UserGroup.id)))


def get_group_by_id(db: Session, group_id: int) -> UserGroup | None:
    return db.get(UserGroup, group_id)


def get_group_by_name(db: Session, name: str) -> UserGroup | None:
    return db.scalar(select(UserGroup).where(UserGroup.name == name))


def get_group_by_code(db: Session, code: str) -> UserGroup | None:
    return db.scalar(select(UserGroup).where(UserGroup.code == code))


def create_group(
    db: Session,
    *,
    name: str,
    code: str,
    parent_id: int | None = None,
    description: str | None = None,
) -> UserGroup:
    row = UserGroup(
        name=name,
        code=code,
        parent_id=parent_id,
        description=description,
    )
    db.add(row)
    db.flush()
    return row


def delete_group(db: Session, group: UserGroup) -> None:
    db.delete(group)
    db.flush()


def count_members_by_group_ids(db: Session, group_ids: list[int]) -> dict[int, int]:
    if not group_ids:
        return {}
    rows = db.execute(
        select(UserGroupMember.group_id, func.count(UserGroupMember.id))
        .where(UserGroupMember.group_id.in_(group_ids))
        .group_by(UserGroupMember.group_id)
    ).all()
    return {gid: int(cnt) for gid, cnt in rows}


def list_members(db: Session, group_id: int) -> list[tuple[UserGroupMember, User]]:
    rows = db.execute(
        select(UserGroupMember, User)
        .join(User, User.id == UserGroupMember.user_id)
        .where(UserGroupMember.group_id == group_id)
        .order_by(UserGroupMember.id)
    ).all()
    return [(m, u) for m, u in rows]


def get_member(db: Session, group_id: int, user_id: int) -> UserGroupMember | None:
    return db.scalar(
        select(UserGroupMember).where(
            UserGroupMember.group_id == group_id,
            UserGroupMember.user_id == user_id,
        )
    )


def add_member(db: Session, group_id: int, user_id: int) -> UserGroupMember:
    row = UserGroupMember(group_id=group_id, user_id=user_id)
    db.add(row)
    db.flush()
    return row


def remove_member(db: Session, row: UserGroupMember) -> None:
    db.delete(row)
    db.flush()


def list_kb_group_grants(
    db: Session, kb_id: int
) -> list[tuple[KnowledgeBaseGroupGrant, UserGroup]]:
    rows = db.execute(
        select(KnowledgeBaseGroupGrant, UserGroup)
        .join(UserGroup, UserGroup.id == KnowledgeBaseGroupGrant.group_id)
        .where(KnowledgeBaseGroupGrant.knowledge_base_id == kb_id)
        .order_by(KnowledgeBaseGroupGrant.id)
    ).all()
    return [(g, grp) for g, grp in rows]


def get_kb_group_grant(
    db: Session, kb_id: int, group_id: int
) -> KnowledgeBaseGroupGrant | None:
    return db.scalar(
        select(KnowledgeBaseGroupGrant).where(
            KnowledgeBaseGroupGrant.knowledge_base_id == kb_id,
            KnowledgeBaseGroupGrant.group_id == group_id,
        )
    )


def upsert_kb_group_grant(
    db: Session, kb_id: int, group_id: int, permission: str
) -> tuple[KnowledgeBaseGroupGrant, str | None]:
    row = get_kb_group_grant(db, kb_id, group_id)
    if row is None:
        row = KnowledgeBaseGroupGrant(
            knowledge_base_id=kb_id,
            group_id=group_id,
            permission=permission,
        )
        db.add(row)
        db.flush()
        return row, None
    prev = row.permission
    row.permission = permission
    db.flush()
    return row, prev


def delete_kb_group_grant(db: Session, row: KnowledgeBaseGroupGrant) -> None:
    db.delete(row)
    db.flush()


def map_kb_permissions_by_user_groups(db: Session, user_id: int) -> dict[int, str]:
    """查询用户通过所有所属用户组获得的知识库最高权限（knowledge_base_id -> permission）。"""
    rows = db.execute(
        select(KnowledgeBaseGroupGrant.knowledge_base_id, KnowledgeBaseGroupGrant.permission)
        .join(
            UserGroupMember,
            UserGroupMember.group_id == KnowledgeBaseGroupGrant.group_id,
        )
        .where(UserGroupMember.user_id == user_id)
    ).all()

    merged: dict[int, str] = {}
    for kb_id, perm in rows:
        if perm not in PERMISSION_LEVEL:
            continue
        cur = merged.get(kb_id)
        if cur is None or PERMISSION_LEVEL[perm] > PERMISSION_LEVEL[cur]:
            merged[kb_id] = perm
    return merged


def list_user_groups(db: Session, user_id: int) -> list[UserGroup]:
    """查询用户所属的全部用户组。"""
    return list(
        db.scalars(
            select(UserGroup)
            .join(UserGroupMember, UserGroupMember.group_id == UserGroup.id)
            .where(UserGroupMember.user_id == user_id)
            .order_by(UserGroup.id)
        )
    )
