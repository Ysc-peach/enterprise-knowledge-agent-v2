"""知识库与成员的请求 / 响应模型。"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# 用 Literal 而不是普通 str：权限值写错在参数校验阶段就被拦下（code=40000），
# 不会变成一条脏数据进数据库
Permission = Literal["read", "write", "admin"]


class KnowledgeBaseCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128, description="知识库名称，全局唯一")
    description: str | None = Field(default=None, max_length=512)
    is_public: bool = Field(default=False, description="True=所有登录用户可读")


class KnowledgeBaseUpdate(BaseModel):
    """全部字段可选，只改传上来的那几项。"""

    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=512)
    is_public: bool | None = None


class KbOwnerOut(BaseModel):
    """列表/详情里展示创建者，前端不用再拿 owner_id 去查一次用户。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str


class KnowledgeBaseOut(BaseModel):
    # from_attributes 允许直接从 SQLAlchemy 对象构造
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    description: str | None
    owner_id: int
    owner: KbOwnerOut
    is_public: bool
    created_at: datetime
    updated_at: datetime
    # 当前登录用户对这个库的权限，方便前端决定按钮显隐（不是数据库字段）
    my_permission: str | None = None
    # 文档统计（由列表/详情接口批量聚合，避免前端再发 N 次请求）
    document_count: int = 0
    latest_doc_updated_at: datetime | None = None
    # V2.1 知识库级专有领域词典
    domain_words: list[str] | None = None


class KnowledgeLexiconUpdate(BaseModel):
    """更新知识库专有领域词典（单库上限 500 词，用于关键词召回动态热加载）。"""

    domain_words: list[str] = Field(
        default_factory=list,
        max_length=500,
        description="专有词列表（自动去重与去空白，长度 >= 2 且 <= 64）",
    )


class KnowledgeLexiconOut(BaseModel):
    knowledge_base_id: int
    domain_words: list[str]


class MemberCandidateOut(BaseModel):
    """授权选人用的最窄用户结构：只有 id + 用户名。

    刻意**不复用** `UserBrief`（它带 is_active / role）或 `UserDetail`（带 email）：
    库级 admin 要给某人授权时只需要知道"这个用户名对应哪个 id"，多一个字段都是
    多余的信息面。选人端点与用户管理页是两个场景，窄结构各留一份是有意的。
    """

    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str


class MemberAdd(BaseModel):
    user_id: int = Field(description="要授权的用户 id")
    permission: Permission = "read"


class MemberOut(BaseModel):
    """成员信息（带上用户名，前端不用再查一次）。"""

    id: int
    user_id: int
    username: str
    permission: str
    created_at: datetime
