"""部门 / 用户组管理与知识库按组授权服务层。"""

import logging

from sqlalchemy.orm import Session

from app.core.exceptions import AppException
from app.core.response import ErrorCode
from app.models.user import User
from app.repositories import group_repository, user_repository
from app.schemas.group import (
    GroupCreate,
    GroupMemberOut,
    GroupOut,
    GroupUpdate,
    KbGroupGrantAdd,
    KbGroupGrantOut,
)
from app.services import audit_service, knowledge_service

logger = logging.getLogger(__name__)


def _check_parent_cycle(db: Session, group_id: int, parent_id: int | None) -> None:
    if parent_id is None:
        return
    if parent_id == group_id:
        raise AppException(ErrorCode.PARAM_ERROR, "不能将自身设为上级部门")
    seen: set[int] = {group_id}
    cur: int | None = parent_id
    while cur is not None:
        if cur in seen:
            raise AppException(ErrorCode.PARAM_ERROR, "部门层级不能形成循环引用")
        seen.add(cur)
        parent = group_repository.get_group_by_id(db, cur)
        if parent is None:
            raise AppException(ErrorCode.NOT_FOUND, "上级部门不存在")
        cur = parent.parent_id


def list_groups(db: Session) -> list[GroupOut]:
    groups = group_repository.list_all_groups(db)
    counts = group_repository.count_members_by_group_ids(db, [g.id for g in groups])
    out: list[GroupOut] = []
    for g in groups:
        item = GroupOut.model_validate(g)
        item.member_count = counts.get(g.id, 0)
        out.append(item)
    return out


def create_group(db: Session, actor: User, payload: GroupCreate) -> GroupOut:
    name = payload.name.strip()
    code = payload.code.strip()
    if group_repository.get_group_by_name(db, name) is not None:
        raise AppException(ErrorCode.PARAM_ERROR, "该部门/用户组名称已存在")
    if group_repository.get_group_by_code(db, code) is not None:
        raise AppException(ErrorCode.PARAM_ERROR, "该部门/用户组编码已存在")
    if payload.parent_id is not None:
        if group_repository.get_group_by_id(db, payload.parent_id) is None:
            raise AppException(ErrorCode.NOT_FOUND, "上级部门不存在")

    group = group_repository.create_group(
        db,
        name=name,
        code=code,
        parent_id=payload.parent_id,
        description=(payload.description or "").strip() or None,
    )
    audit_service.record_group_create(
        db, actor=actor, group_id=group.id, group_name=group.name, group_code=group.code
    )
    db.commit()
    logger.info("创建用户组 group_id=%s code=%s by=%s", group.id, group.code, actor.username)
    item = GroupOut.model_validate(group)
    item.member_count = 0
    return item


def update_group(db: Session, actor: User, group_id: int, payload: GroupUpdate) -> GroupOut:
    group = group_repository.get_group_by_id(db, group_id)
    if group is None:
        raise AppException(ErrorCode.NOT_FOUND, "部门/用户组不存在")

    data = payload.model_dump(exclude_unset=True)
    if "name" in data and data["name"] is not None:
        new_name = data["name"].strip()
        same = group_repository.get_group_by_name(db, new_name)
        if same is not None and same.id != group.id:
            raise AppException(ErrorCode.PARAM_ERROR, "该部门/用户组名称已存在")
        group.name = new_name
    if "parent_id" in data:
        _check_parent_cycle(db, group.id, data["parent_id"])
        group.parent_id = data["parent_id"]
    if "description" in data:
        group.description = (data["description"] or "").strip() or None

    db.commit()
    counts = group_repository.count_members_by_group_ids(db, [group.id])
    item = GroupOut.model_validate(group)
    item.member_count = counts.get(group.id, 0)
    return item


def delete_group(db: Session, actor: User, group_id: int) -> None:
    group = group_repository.get_group_by_id(db, group_id)
    if group is None:
        raise AppException(ErrorCode.NOT_FOUND, "部门/用户组不存在")
    gid, gname, gcode = group.id, group.name, group.code
    audit_service.record_group_delete(
        db, actor=actor, group_id=gid, group_name=gname, group_code=gcode
    )
    group_repository.delete_group(db, group)
    db.commit()
    logger.info("删除用户组 group_id=%s code=%s by=%s", gid, gcode, actor.username)


def list_group_members(db: Session, group_id: int) -> list[GroupMemberOut]:
    group = group_repository.get_group_by_id(db, group_id)
    if group is None:
        raise AppException(ErrorCode.NOT_FOUND, "部门/用户组不存在")
    pairs = group_repository.list_members(db, group_id)
    return [
        GroupMemberOut(
            id=m.id,
            group_id=m.group_id,
            user_id=u.id,
            username=u.username,
            email=u.email,
            is_active=u.is_active,
            created_at=m.created_at,
        )
        for m, u in pairs
    ]


def add_group_member(
    db: Session, actor: User, group_id: int, target_user_id: int
) -> GroupMemberOut:
    group = group_repository.get_group_by_id(db, group_id)
    if group is None:
        raise AppException(ErrorCode.NOT_FOUND, "部门/用户组不存在")
    target = user_repository.get_by_id(db, target_user_id)
    if target is None:
        raise AppException(ErrorCode.NOT_FOUND, "用户不存在")

    existing = group_repository.get_member(db, group_id, target_user_id)
    if existing is None:
        existing = group_repository.add_member(db, group_id, target_user_id)
        audit_service.record_group_member_add(
            db, actor=actor, group_id=group.id, group_name=group.name, target_user=target
        )
        db.commit()

    return GroupMemberOut(
        id=existing.id,
        group_id=existing.group_id,
        user_id=target.id,
        username=target.username,
        email=target.email,
        is_active=target.is_active,
        created_at=existing.created_at,
    )


def remove_group_member(
    db: Session, actor: User, group_id: int, target_user_id: int
) -> None:
    group = group_repository.get_group_by_id(db, group_id)
    if group is None:
        raise AppException(ErrorCode.NOT_FOUND, "部门/用户组不存在")
    row = group_repository.get_member(db, group_id, target_user_id)
    if row is None:
        raise AppException(ErrorCode.NOT_FOUND, "该用户不在此部门/用户组中")
    target = user_repository.get_by_id(db, target_user_id)
    target_name = target.username if target else f"user#{target_user_id}"
    group_repository.remove_member(db, row)
    audit_service.record_group_member_remove(
        db,
        actor=actor,
        group_id=group.id,
        group_name=group.name,
        target_user_id=target_user_id,
        target_username=target_name,
    )
    db.commit()


# ==================== 知识库按组授权 ====================


def list_kb_group_grants(db: Session, user: User, kb_id: int) -> list[KbGroupGrantOut]:
    knowledge_service.ensure_kb_permission(db, user, kb_id, knowledge_service.PERM_ADMIN)
    pairs = group_repository.list_kb_group_grants(db, kb_id)
    return [
        KbGroupGrantOut(
            id=grant.id,
            knowledge_base_id=grant.knowledge_base_id,
            group_id=grp.id,
            group_name=grp.name,
            group_code=grp.code,
            permission=grant.permission,
            created_at=grant.created_at,
        )
        for grant, grp in pairs
    ]


def grant_kb_group(
    db: Session, actor: User, kb_id: int, payload: KbGroupGrantAdd
) -> KbGroupGrantOut:
    kb = knowledge_service.ensure_kb_permission(
        db, actor, kb_id, knowledge_service.PERM_ADMIN
    )
    grp = group_repository.get_group_by_id(db, payload.group_id)
    if grp is None:
        raise AppException(ErrorCode.NOT_FOUND, "部门/用户组不存在")

    grant, previous = group_repository.upsert_kb_group_grant(
        db, kb_id, grp.id, payload.permission
    )
    if previous != payload.permission:
        audit_service.record_group_grant(
            db,
            actor=actor,
            kb=kb,
            group_id=grp.id,
            group_name=grp.name,
            permission=payload.permission,
            previous=previous,
        )
    db.commit()
    return KbGroupGrantOut(
        id=grant.id,
        knowledge_base_id=grant.knowledge_base_id,
        group_id=grp.id,
        group_name=grp.name,
        group_code=grp.code,
        permission=grant.permission,
        created_at=grant.created_at,
    )


def revoke_kb_group(db: Session, actor: User, kb_id: int, group_id: int) -> None:
    kb = knowledge_service.ensure_kb_permission(
        db, actor, kb_id, knowledge_service.PERM_ADMIN
    )
    grant = group_repository.get_kb_group_grant(db, kb_id, group_id)
    if grant is None:
        raise AppException(ErrorCode.NOT_FOUND, "该用户组未获得此知识库授权")
    grp = group_repository.get_group_by_id(db, group_id)
    grp_name = grp.name if grp else f"group#{group_id}"
    prev = grant.permission
    group_repository.delete_kb_group_grant(db, grant)
    audit_service.record_group_revoke(
        db,
        actor=actor,
        kb=kb,
        group_id=group_id,
        group_name=grp_name,
        previous=prev,
    )
    db.commit()
