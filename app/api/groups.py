"""部门 / 用户组管理接口（仅系统管理员）。"""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import require_admin
from app.core.response import ApiResponse, success
from app.db.session import get_db
from app.models.user import User
from app.schemas.group import (
    GroupCreate,
    GroupMemberAdd,
    GroupMemberOut,
    GroupOut,
    GroupUpdate,
)
from app.services import group_service

router = APIRouter(prefix="/groups", tags=["部门与用户组"])


@router.get("", response_model=ApiResponse[list[GroupOut]], summary="部门/用户组列表")
def list_groups(
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    return success([g.model_dump(mode="json") for g in group_service.list_groups(db)])


@router.post("", response_model=ApiResponse[GroupOut], summary="创建部门/用户组")
def create_group(
    payload: GroupCreate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    item = group_service.create_group(db, admin, payload)
    return success(item.model_dump(mode="json"), "创建成功")


@router.put("/{group_id}", response_model=ApiResponse[GroupOut], summary="修改部门/用户组")
def update_group(
    group_id: int,
    payload: GroupUpdate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    item = group_service.update_group(db, admin, group_id, payload)
    return success(item.model_dump(mode="json"), "修改成功")


@router.delete("/{group_id}", summary="删除部门/用户组")
def delete_group(
    group_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    group_service.delete_group(db, admin, group_id)
    return success(None, "删除成功")


@router.get(
    "/{group_id}/members",
    response_model=ApiResponse[list[GroupMemberOut]],
    summary="查看部门/用户组成员",
)
def list_members(
    group_id: int,
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    items = group_service.list_group_members(db, group_id)
    return success([m.model_dump(mode="json") for m in items])


@router.post(
    "/{group_id}/members",
    response_model=ApiResponse[GroupMemberOut],
    summary="向部门/用户组添加成员",
)
def add_member(
    group_id: int,
    payload: GroupMemberAdd,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    item = group_service.add_group_member(db, admin, group_id, payload.user_id)
    return success(item.model_dump(mode="json"), "已加入部门/用户组")


@router.delete("/{group_id}/members/{target_user_id}", summary="移出部门/用户组成员")
def remove_member(
    group_id: int,
    target_user_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    group_service.remove_group_member(db, admin, group_id, target_user_id)
    return success(None, "已移出部门/用户组")
