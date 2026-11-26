"""部门 / 用户组与按组授权的请求与响应模型。"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Permission = Literal["read", "write", "admin"]


class GroupCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64, description="部门/用户组名称")
    code: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9_\-]+$",
        description="唯一编码（字母/数字/下划线/短横线）",
    )
    parent_id: int | None = Field(default=None, ge=1, description="上级部门 ID（可选）")
    description: str | None = Field(default=None, max_length=255)


class GroupUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    parent_id: int | None = Field(default=None, ge=1)
    description: str | None = Field(default=None, max_length=255)


class GroupOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    code: str
    parent_id: int | None = None
    description: str | None = None
    member_count: int = 0
    created_at: datetime
    updated_at: datetime


class GroupMemberAdd(BaseModel):
    user_id: int = Field(ge=1)


class GroupMemberOut(BaseModel):
    id: int
    group_id: int
    user_id: int
    username: str
    email: str
    is_active: bool
    created_at: datetime


class KbGroupGrantAdd(BaseModel):
    group_id: int = Field(ge=1)
    permission: Permission = "read"


class KbGroupGrantOut(BaseModel):
    id: int
    knowledge_base_id: int
    group_id: int
    group_name: str
    group_code: str
    permission: str
    created_at: datetime
