"""知识库接口。

权限矩阵：
  GET    /api/knowledge                     登录即可（只返回自己可见的）
  POST   /api/knowledge                     系统 admin（require_admin）
  GET    /api/knowledge/{id}                对该库 read
  PUT    /api/knowledge/{id}                对该库 admin（库级管理员）
  DELETE /api/knowledge/{id}                系统 admin（require_admin）
  GET    /api/knowledge/{id}/members        对该库 admin
  POST   /api/knowledge/{id}/members        对该库 admin
  DELETE /api/knowledge/{id}/members/{uid}  对该库 admin
  POST   /api/knowledge/{id}/vectorize      对该库 write（批量向量化该库所有已完成的文档）

设计取舍：创建 / 删除属于系统级生命周期操作，走 require_admin；
库内的修改与成员管理下放给库级 admin（owner 天然是库级 admin）。
"""

import logging

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, rate_limit, require_admin
from app.core.response import ApiResponse, success
from app.db.session import get_db
from app.models.knowledge_base import KnowledgeBase
from app.models.user import User
from app.repositories import document_repository
from app.schemas.group import GroupOut, KbGroupGrantAdd, KbGroupGrantOut
from app.schemas.job import IngestionJobOut
from app.schemas.knowledge import (
    KnowledgeBaseCreate,
    KnowledgeBaseOut,
    KnowledgeBaseUpdate,
    KnowledgeLexiconOut,
    KnowledgeLexiconUpdate,
    MemberAdd,
    MemberCandidateOut,
)
from app.schemas.search import VectorizeResult
from app.services import (
    group_service,
    ingestion_service,
    knowledge_service,
    user_service,
    vector_service,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/knowledge", tags=["知识库"])


def _kb_out(
    kb: KnowledgeBase,
    perm: str | None,
    *,
    doc_stats: tuple[int, object] | None = None,
) -> dict:
    """拼知识库的响应体。

    my_permission 与 doc_stats 由调用方批量算好传进来，避免 N+1 查询。
    """
    data = KnowledgeBaseOut.model_validate(kb).model_dump(mode="json")
    data["my_permission"] = perm
    if doc_stats is not None:
        count, latest = doc_stats
        data["document_count"] = count
        data["latest_doc_updated_at"] = latest.isoformat() if latest is not None else None
    return data


@router.get("", summary="知识库列表（只返回我有权访问的）")
def list_knowledge(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    items = knowledge_service.list_my_kbs(db, current_user)
    stats_map = document_repository.stats_by_kb_ids(db, [kb.id for kb, _ in items])
    return success([_kb_out(kb, perm, doc_stats=stats_map.get(kb.id, (0, None))) for kb, perm in items])


@router.post("", summary="创建知识库（仅系统管理员）")
def create_knowledge(
    payload: KnowledgeBaseCreate,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    kb = knowledge_service.create_kb(db, payload, admin)
    return success(_kb_out(kb, knowledge_service.get_my_permission(db, admin, kb)), "创建成功")


@router.get("/{kb_id}", summary="知识库详情")
def get_knowledge(
    kb_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    kb = knowledge_service.ensure_kb_permission(db, current_user, kb_id, "read")
    stats = document_repository.stats_by_kb_ids(db, [kb.id]).get(kb.id, (0, None))
    return success(
        _kb_out(kb, knowledge_service.get_my_permission(db, current_user, kb), doc_stats=stats)
    )


@router.put("/{kb_id}", summary="修改知识库")
def update_knowledge(
    kb_id: int,
    payload: KnowledgeBaseUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    kb = knowledge_service.update_kb(db, current_user, kb_id, payload)
    stats = document_repository.stats_by_kb_ids(db, [kb.id]).get(kb.id, (0, None))
    return success(
        _kb_out(kb, knowledge_service.get_my_permission(db, current_user, kb), doc_stats=stats),
        "修改成功",
    )


@router.delete("/{kb_id}", summary="删除知识库（仅系统管理员）")
def delete_knowledge(
    kb_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    knowledge_service.delete_kb(db, kb_id, admin)
    return success(None, "删除成功")


@router.get("/{kb_id}/member-candidates", summary="授权选人：按用户名找候选（需对该库 admin）")
def member_candidates(
    kb_id: int,
    keyword: str = Query(..., min_length=1, max_length=64, description="按用户名/邮箱模糊查"),
    limit: int = Query(default=20, ge=1, le=50),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """给"添加成员"下拉框用的窄端点 —— **库级 admin** 按名字找 user_id。

    为什么不放开 `/api/users`：那条是 require_admin（系统管理员），
    而库级 admin 管成员时同样需要"按名字找人"。这里用**同一套权限**作为闸门
    （`ensure_kb_permission(PERM_ADMIN)`），因此管理员能搜的库 admin 也能搜，
    无关的库照样 404。

    `keyword` 必填：不提供"列出全站用户"的入口 —— 授权场景永远是按名字找具体的人，
    全量清单没有用处，只是把用户名录摊给更多人。
    返回 `MemberCandidateOut`（**只有 id + username**）—— 比 `/api/users` 的
    `UserBrief`（还带 is_active / role）更窄：授权选人只需要"用户名→id"这一件事。
    """
    knowledge_service.ensure_kb_permission(db, current_user, kb_id, "admin")
    users = user_service.list_users(db, keyword=keyword, limit=limit)
    return success([MemberCandidateOut.model_validate(u).model_dump(mode="json") for u in users])


@router.get("/{kb_id}/members", summary="成员列表")
def list_members(
    kb_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    members = knowledge_service.list_members(db, current_user, kb_id)
    return success([m.model_dump(mode="json") for m in members])


@router.post("/{kb_id}/members", summary="添加成员 / 修改成员权限")
def grant_member(
    kb_id: int,
    payload: MemberAdd,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    member = knowledge_service.grant_member(db, current_user, kb_id, payload)
    return success(member.model_dump(mode="json"), "授权成功")


@router.delete("/{kb_id}/members/{target_user_id}", summary="移除成员")
def revoke_member(
    kb_id: int,
    target_user_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    knowledge_service.revoke_member(db, current_user, kb_id, target_user_id)
    return success(None, "已移除")


@router.get(
    "/{kb_id}/group-candidates",
    response_model=ApiResponse[list[GroupOut]],
    summary="按组授权选组列表（需对该库 admin）",
)
def group_candidates(
    kb_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    knowledge_service.ensure_kb_permission(db, current_user, kb_id, "admin")
    return success([g.model_dump(mode="json") for g in group_service.list_groups(db)])


@router.get(
    "/{kb_id}/group-grants",
    response_model=ApiResponse[list[KbGroupGrantOut]],
    summary="查看知识库按部门/用户组授权列表",
)
def list_group_grants(
    kb_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    items = group_service.list_kb_group_grants(db, current_user, kb_id)
    return success([g.model_dump(mode="json") for g in items])


@router.post(
    "/{kb_id}/group-grants",
    response_model=ApiResponse[KbGroupGrantOut],
    summary="按部门/用户组授权知识库（新增或调整权限档位）",
)
def grant_group(
    kb_id: int,
    payload: KbGroupGrantAdd,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    item = group_service.grant_kb_group(db, current_user, kb_id, payload)
    return success(item.model_dump(mode="json"), "按组授权成功")


@router.delete("/{kb_id}/group-grants/{group_id}", summary="撤销部门/用户组对知识库的授权")
def revoke_group(
    kb_id: int,
    group_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    group_service.revoke_kb_group(db, current_user, kb_id, group_id)
    return success(None, "已撤销组授权")


@router.post(
    "/{kb_id}/vectorize",
    response_model=ApiResponse[VectorizeResult],
    summary="批量向量化该知识库所有已完成的文档",
)
def vectorize_knowledge(
    kb_id: int,
    _: None = Depends(rate_limit("vectorize")),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    data = vector_service.vectorize_kb(db, current_user, kb_id)
    # 写成功但没落盘 ≠ 没事：重启后那批向量对检索就是不可见的，必须当场说出来
    tail = "" if data["flushed"] else "（未落盘，重启后可能检索不到，请到「知识库」的向量库自检查看）"
    return success(data, f"向量化完成，写入 {data['vectorized']} 条{tail}")


@router.post(
    "/{kb_id}/vectorize-async",
    response_model=ApiResponse[IngestionJobOut],
    summary="异步批量向量化该知识库所有已完成的文档（返回可追踪任务）",
)
def vectorize_knowledge_async(
    kb_id: int,
    background_tasks: BackgroundTasks,
    _: None = Depends(rate_limit("vectorize")),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    job = ingestion_service.enqueue_kb_vectorize(db, user=current_user, kb_id=kb_id)
    ingestion_service.dispatch_job(job.id, background_tasks=background_tasks)
    return success(
        IngestionJobOut.model_validate(job).model_dump(mode="json"),
        "批量向量化任务已入队，请在后台任务或文档列表查看进度",
    )


@router.get(
    "/{kb_id}/lexicon",
    response_model=ApiResponse[KnowledgeLexiconOut],
    summary="查看知识库专有领域词典（需 read 权限）",
)
def get_knowledge_lexicon(
    kb_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    words = knowledge_service.get_kb_lexicon(db, current_user, kb_id)
    return success({"knowledge_base_id": kb_id, "domain_words": words})


@router.put(
    "/{kb_id}/lexicon",
    response_model=ApiResponse[KnowledgeLexiconOut],
    summary="更新知识库专有领域词典（需对该库 admin 权限）",
)
def update_knowledge_lexicon(
    kb_id: int,
    payload: KnowledgeLexiconUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    words = knowledge_service.update_kb_lexicon(db, current_user, kb_id, payload.domain_words)
    return success({"knowledge_base_id": kb_id, "domain_words": words}, "专有词典已更新")
