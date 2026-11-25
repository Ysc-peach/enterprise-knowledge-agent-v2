"""向量化与向量检索的编排。

职责边界：
  - 本文件不直接碰 Milvus 客户端，只调 `rag/vector_store.py` 的接口
  - 本文件不直接碰 HTTP，只调 `rag/embedding.py`
  - **权限过滤在这里算，并且是"在检索阶段过滤"**：
    先用 knowledge_service.get_accessible_kb_ids() 算出允许的 kb_id，
    再把它们作为 filter 表达式交给 Milvus —— 而不是先把全部向量捞回来再筛。

与文档处理的关系：
  向量化是**独立的一步**，不在 `process_document()` 的后台任务里自动做。
  原因：向量化依赖外部服务（硅基流动 API + Milvus）。
  如果塞进文档处理流程，那么 Milvus 一挂，"上传文档"这个功能就整个不可用了，
  而且 Phase 4 的文档测试会被迫去打真实外部接口。
  拆开之后：文档处理只依赖本地文件系统，向量化失败可以单独重试，互不影响。
"""

import logging
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.core.exceptions import AppException
from app.core.response import ErrorCode
from app.models.document import (
    STATUS_COMPLETED,
    VECTOR_STATUS_FAILED,
    VECTOR_STATUS_INDEXED,
    VECTOR_STATUS_PROCESSING,
    Document,
    current_document_condition,
    is_current,
)
from app.models.document_chunk import DocumentChunk
from app.models.knowledge_base import KnowledgeBase
from app.models.user import User
from app.rag import embedding, keyword, reranker, vector_store
from app.rag.fusion import rrf_merge
from app.rag.retrievers import MilvusVectorRetriever, MySQLKeywordRetriever
from app.rag.types import RetrievedChunk
from app.repositories import (
    document_chunk_repository,
    document_parent_chunk_repository,
    document_repository,
    knowledge_repository,
)
from app.services import knowledge_service

logger = logging.getLogger(__name__)

NO_ACCESS_MSG = "文档不存在或无权访问"
_vector_retriever = MilvusVectorRetriever()
_keyword_retriever = MySQLKeywordRetriever()


# ==================== 向量化 ====================


def _embedding_input(chunk: DocumentChunk, doc_name: str | None = None) -> str:
    """构造向量化输入：有章节路径时拼入上下文锚点，原文列仍保持纯文本。"""
    if chunk.section_path:
        prefix = f"【{doc_name}｜{chunk.section_path}】" if doc_name else f"【{chunk.section_path}】"
        return f"{prefix}\n{chunk.content}"
    return chunk.content


def _embed_chunks(
    chunks: list[DocumentChunk], kb_id: int, *, doc_name: str | None = None
) -> list[vector_store.ChunkVector]:
    """把一批 chunk 转成待写入 Milvus 的行。

    chunk 表里没有 knowledge_base_id（它挂在 document 上），
    所以 kb_id 由调用方传进来 —— 这也正是 Milvus 侧能做权限过滤的前提。
    """
    vectors = embedding.embed_texts([_embedding_input(c, doc_name) for c in chunks])
    return [
        vector_store.ChunkVector(
            chunk_id=chunk.id,
            document_id=chunk.document_id,
            knowledge_base_id=kb_id,
            page_number=chunk.page_number,
            vector=vector,
        )
        for chunk, vector in zip(chunks, vectors)
    ]


def vectorize_document_internal(
    db: Session, doc: Document, *, do_flush: bool = True
) -> dict:
    """无鉴权的内部文档向量化核心（同步更新 doc.vector_status / vectorized_at）。

    供 `vectorize_document`、`vectorize_kb` 与异步 Worker 共用，避免状态流转漂移。
    """
    if doc.status != STATUS_COMPLETED:
        raise AppException(
            ErrorCode.PARAM_ERROR,
            f"文档尚未处理完成（当前状态 {doc.status}），请等状态变为 completed 再向量化",
        )

    chunks = document_chunk_repository.list_by_document(db, doc.id)
    if not chunks:
        raise AppException(ErrorCode.PARAM_ERROR, "该文档没有切分块，无法向量化")

    doc_id = doc.id
    kb_id = doc.knowledge_base_id
    doc_name = doc.filename
    doc.vector_status = VECTOR_STATUS_PROCESSING
    db.commit()

    try:
        vector_store.ensure_collection()
        vector_store.delete_by_document(doc_id)
        rows = _embed_chunks(chunks, kb_id, doc_name=doc_name)
        written = vector_store.upsert(rows)
        flushed = (vector_store.flush() if written else True) if do_flush else True
    except Exception:
        db.rollback()
        fresh = document_repository.get_by_id(db, doc_id)
        if fresh is not None:
            fresh.vector_status = VECTOR_STATUS_FAILED
            db.commit()
        raise

    fresh = document_repository.get_by_id(db, doc_id)
    if fresh is not None:
        fresh.vector_status = VECTOR_STATUS_INDEXED
        fresh.vectorized_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db.commit()

    logger.info(
        "文档向量化完成 doc_id=%s chunks=%s collection=%s flushed=%s",
        doc_id, written, settings.MILVUS_COLLECTION, flushed,
    )
    return {"collection": settings.MILVUS_COLLECTION, "vectorized": written, "flushed": flushed}


def vectorize_document(db: Session, user: User, document_id: int) -> dict:
    """把一份文档的全部 chunk 向量化并写入 Milvus。

    向量化会写 Milvus，所以按"写操作"要求 -- 需要对该知识库有 write 权限。
    """
    doc = document_repository.get_by_id(db, document_id)
    if doc is None:
        raise AppException(ErrorCode.NOT_FOUND, NO_ACCESS_MSG)

    try:
        knowledge_service.ensure_kb_permission(
            db, user, doc.knowledge_base_id, knowledge_service.PERM_WRITE
        )
    except AppException:
        raise AppException(ErrorCode.NOT_FOUND, NO_ACCESS_MSG)

    return vectorize_document_internal(db, doc, do_flush=True)


def vectorize_kb(db: Session, user: User, kb_id: int) -> dict:
    """把一个知识库下**所有已处理完成**的文档一次性向量化。

    给"批量补数据"用：一份一份点太麻烦，而演示时需要库里先有数据才能检索。
    """
    knowledge_service.ensure_kb_permission(db, user, kb_id, knowledge_service.PERM_WRITE)

    docs = [
        d for d in document_repository.list_by_kb(db, kb_id)
        if d.status == STATUS_COMPLETED
    ]
    if not docs:
        raise AppException(ErrorCode.PARAM_ERROR, "该知识库下没有已处理完成的文档")

    vector_store.ensure_collection()
    written = 0
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for doc in docs:
        chunks = document_chunk_repository.list_by_document(db, doc.id)
        if not chunks:
            continue
        # 每份文档先清旧向量再写，理由同 vectorize_document
        try:
            vector_store.delete_by_document(doc.id)
            written += vector_store.upsert(_embed_chunks(chunks, kb_id, doc_name=doc.filename))
            doc.vector_status = VECTOR_STATUS_INDEXED
            doc.vectorized_at = now
        except Exception:
            doc.vector_status = VECTOR_STATUS_FAILED
            db.commit()
            raise

    db.commit()
    flushed = vector_store.flush() if written else True
    logger.info(
        "知识库向量化完成 kb_id=%s documents=%s chunks=%s flushed=%s",
        kb_id, len(docs), written, flushed,
    )
    return {"collection": settings.MILVUS_COLLECTION, "vectorized": written, "flushed": flushed}


# ==================== 检索 ====================


def _resolve_search_scope(
    db: Session, user: User, kb_ids: list[int] | None
) -> list[int] | None:
    """算出本次检索真正允许的范围。

    返回 None = 不受限（系统管理员）；返回 [] = 一个可检索的库都没有。

    **关键安全点**：客户端传来的 kb_ids 只是一个"缩小范围"的请求，
    必须和用户实际权限求交集 —— 绝不能直接拿去当过滤条件，
    否则前端传个别人的 kb_id 就能搜到不该看的内容。
    """
    allowed = knowledge_service.get_accessible_kb_ids(db, user)

    if allowed is None:
        # 系统管理员：不传就全量检索；传了就按传的收窄
        return sorted(set(kb_ids)) if kb_ids else None

    allowed_set = set(allowed)
    if kb_ids:
        return sorted(allowed_set & set(kb_ids))
    return sorted(allowed_set)


def _load_scope_domain_words(db: Session, scope: list[int] | None) -> list[str]:
    """加载本次检索范围内知识库配置的专有领域词典（单条轻查询）。"""
    stmt = select(KnowledgeBase.domain_words).where(KnowledgeBase.domain_words.is_not(None))
    if scope is not None:
        if not scope:
            return []
        stmt = stmt.where(KnowledgeBase.id.in_(scope))
    words: list[str] = []
    seen: set[str] = set()
    for raw_list in db.scalars(stmt).all():
        if not isinstance(raw_list, list):
            continue
        for w in raw_list:
            if isinstance(w, str):
                clean = w.strip()
                if len(clean) >= 2 and clean not in seen:
                    seen.add(clean)
                    words.append(clean)
    return words


def _keyword_recall(
    db: Session, query: str, scope: list[int] | None, limit: int
) -> list[vector_store.SearchHit]:
    """关键词路召回：动态领域词 + jieba 提词 → MySQL 字面/FULLTEXT 匹配 → 转成与向量路同构的 hits。"""
    extra_words = _load_scope_domain_words(db, scope)
    keywords = keyword.extract_keywords(query, extra_words=extra_words or None)
    if not keywords:
        return []
    rows = document_chunk_repository.search_by_keywords(db, keywords, scope, limit)
    if not rows:
        return []

    # 覆盖率 = 命中词数 / 提词总数。与余弦分同落 0~1，展示口径一致
    # （严格说是"词项覆盖率"而不是"相似度"—— 检索层已按 retrieval_path 标出来源，
    #  前端对"仅关键词"显示「关键词匹配」，不再混叫"相似度"）
    total = len(keywords)
    doc_ids = sorted({chunk.document_id for chunk, _ in rows})
    doc_map = {d.id: d for d in document_repository.get_by_ids(db, doc_ids)}

    hits: list[vector_store.SearchHit] = []
    for chunk, hit_count in rows:
        doc = doc_map.get(chunk.document_id)
        if doc is None:
            # 文档已被删而块还残留（外键未生效的历史数据）：与孤儿向量同性质，跳过
            continue
        hits.append(
            vector_store.SearchHit(
                chunk_id=chunk.id,
                document_id=chunk.document_id,
                knowledge_base_id=doc.knowledge_base_id,
                page_number=chunk.page_number,
                score=round(min(1.0, hit_count / total), 4),
            )
        )
    return hits


def _hydrate(
    db: Session, hits: list[vector_store.SearchHit]
) -> tuple[list[RetrievedChunk], int, int]:
    """用 Milvus 命中的 chunk_id 回 MySQL 取正文，并**以 MySQL 为权威复核**。

    返回 `(结果列表, 孤儿数, 非现行数)`。

    这一层做三件事，都不是"顺手"：

    1. **权威归属**：`knowledge_base_id` 取 `doc` 上的值，不取 `hit` 上的。
       Milvus 那份是写入时的副本，重建、库间调整都会让它和 MySQL 不一致；
       而这个字段最终进 `messages.sources`，是撤权后回放脱敏的**唯一判据**。
       关键词路（`_keyword_recall`）本来用的就是 `doc.knowledge_base_id`，
       两条路口径不同才是真问题。
    2. **时效复核**：非现行（被取代 / 已废止）的文档命中一律丢弃并单独计数。
       向量库里那份向量还在，检索照样命中 —— 挡在 SQL 侧只挡住了关键词路。
    3. **孤儿口径**：块在、文档行没了，也算孤儿（同一种"占名额但不给内容"），
       以前它带着 `"(文档已删除)"` 的文件名把正文照原样返回，还不进计数。

    **为什么要把两个计数都返回**：它们白占 top_k 名额，让用户拿到的结果**变少**
    ——而这一点以前只体现在日志里。实测踩过一次：为了查"为什么只返回 1 条"
    把 limit、索引、一致性、加载状态全查了一遍，最后才发现是别的知识库的孤儿向量
    在占名额。有了计数，那次排查就变成看两个数字。
    （孤儿数与非现行数不能合并成一个：前者是"清理没跑完"，后者是"内容治理"，
    查的方向完全不同。）

    Milvus 里刻意不存正文（大文本不适合放向量库），所以必须要回库取。批量取，避免 N+1。
    """
    if not hits:
        return [], 0, 0

    chunk_ids = [h.chunk_id for h in hits]
    doc_ids = sorted({h.document_id for h in hits})
    chunk_map = {c.id: c for c in document_chunk_repository.get_by_ids(db, chunk_ids)}
    doc_map = {d.id: d for d in document_repository.get_by_ids(db, doc_ids)}
    parent_ids = sorted({c.parent_id for c in chunk_map.values() if c.parent_id is not None})
    parent_map = {
        p.id: p.content for p in document_parent_chunk_repository.get_by_ids(db, parent_ids)
    }

    results: list[dict] = []
    skipped_orphans = 0
    dropped_non_current = 0
    for hit in hits:
        chunk = chunk_map.get(hit.chunk_id)
        doc = doc_map.get(hit.document_id)
        if chunk is None or doc is None:
            logger.warning(
                "检索命中孤儿向量 chunk_id=%s（%s 在 MySQL 中已不存在）",
                hit.chunk_id, "切块" if chunk is None else "所属文档",
            )
            skipped_orphans += 1
            continue
        if not is_current(doc):
            logger.info(
                "检索命中非现行文档，已丢弃 chunk_id=%s document_id=%s 被取代=%s 废止=%s",
                hit.chunk_id, doc.id, doc.superseded_by_id, doc.retired_at,
            )
            dropped_non_current += 1
            continue
        results.append(
            {
                "chunk_id": chunk.id,
                "document_id": chunk.document_id,
                "document_name": doc.filename,
                "knowledge_base_id": doc.knowledge_base_id,
                "page_number": chunk.page_number,
                "section_path": chunk.section_path,
                "parent_id": chunk.parent_id,
                "parent_content": parent_map.get(chunk.parent_id) if chunk.parent_id else None,
                "score": hit.score,
                "content": chunk.content,
                "transcribed": bool((chunk.meta or {}).get("extracted_by")),
                "effective_date": doc.effective_date,
                "version_tag": doc.version_tag,
            }
        )
    return results, skipped_orphans, dropped_non_current


def expand_parent_context(results: list[dict]) -> list[dict]:
    """Parent-Child 上下文回拼（用于生成阶段拼装 Prompt）。

    规则：
      - 当 `RAG_PARENT_CONTEXT_ENABLED=False` 时原样返回；
      - 命中多个同属一个 `parent_id` 的子块时去重合并（保留排在最前的高分子块 `chunk_id`/`score`/页码）；
      - 将 `parent_content` 替换为给 LLM 的 `content`（存量无 `parent_id` 的子块自动原样保留）。
    """
    if not settings.RAG_PARENT_CONTEXT_ENABLED or not results:
        return results
    out: list[dict] = []
    seen_parents: set[int] = set()
    for item in results:
        pid = item.get("parent_id")
        pcontent = item.get("parent_content")
        if pid is not None and pcontent:
            if pid in seen_parents:
                continue
            seen_parents.add(pid)
            out.append({**item, "content": pcontent})
        else:
            out.append(item)
    return out


# "没重排"的原因。排障时这三者的含义差别很大，所以显式给出来而不是只给一个 false：
#   全局开关关掉 / 只有一条候选（排序无意义）/ 重排服务失败已降级
RERANK_SKIP_DISABLED = "disabled"
RERANK_SKIP_NO_SCOPE = "no_scope"
RERANK_SKIP_SINGLE = "single_candidate"
RERANK_SKIP_FAILED = "failed"


def _apply_rerank(query: str, results: list[dict], top_k: int) -> tuple[list[dict], str | None]:
    """用 reranker 重排候选，返回 `(新顺序的结果, 未重排的原因)`。

    **失败必须降级，不能抛错**：rerank 是"锦上添花"，服务抖一下绝不能让整个问答答不出来。
    这与 embedding 的处理**相反** —— 那边拿不到查询向量就根本无法检索，所以必须失败。

    降级后仍是可用的检索结果（只是顺序回到向量分数），所以对用户表现为"答案略差"，
    而不是"功能坏了"。成功时原因返回 None。
    """
    try:
        pairs = reranker.rerank(query, [r["content"] for r in results], top_n=top_k)
    except AppException as exc:
        logger.warning("重排失败，降级为向量分数顺序：%s", exc.message)
        return results[:top_k], RERANK_SKIP_FAILED

    if not pairs:
        logger.warning("重排未返回结果，降级为向量分数顺序")
        return results[:top_k], RERANK_SKIP_FAILED

    out: list[dict] = []
    for index, score in pairs:
        item = dict(results[index])
        # 同时保留向量相似度：调试台/接口上能直接看出"重排到底改变了什么"
        item["vector_score"] = results[index]["score"]
        item["score"] = score
        out.append(item)
    return out, None


def search(
    db: Session,
    user: User,
    query: str,
    kb_ids: list[int] | None = None,
    top_k: int = 5,
    rerank: bool = False,
) -> dict:
    """检索：算权限 → 双路召回（向量 + 关键词）→ RRF 融合 → 回库取正文 →（可选）重排。

    `rerank=True` 时走**两段式**：先多召回 `RAG_CANDIDATE_K` 条（保召回率），
    再由 reranker 精排到 top_k（保精度）。默认关 —— 所以 `/api/search` 默认不做重排，
    正好可以和自己对比"重排到底有没有用"；`/api/chat` 显式开启。

    `RAG_HYBRID_ENABLED`（默认开）时另走**关键词路**：jieba 提词做 MySQL 字面匹配，
    两路候选按名次 RRF 融合 —— 补纯向量对编号/专有名词不敏感的短板；
    关掉即退回纯向量（对照排查用）。关键词路空跑不拖累检索（融合对空路透明）。

    ⚠️ **任何新增的检索出口都必须经过 `_hydrate`，不要自己拼 Milvus 命中结果。**
    `_hydrate` 是"以 MySQL 为权威复核"那一层，它同时负责剔除孤儿向量、**剔除被取代
    与已废止的文档**、复核 kb 归属。绕过它的后果不是报错，是**废止文档重新进入引用**
    —— 用户会拿到一份已经作废的制度，而且看起来完全正常。
    这条要求由 `tests/test_retrieval_types.py::test_every_producer_applies_the_freshness_rule`
    守着：新增生产者（往 PRODUCERS 名单里加的那种函数）没过 `is_current` 就会红。
    """
    scope = _resolve_search_scope(db, user, kb_ids)

    if scope == []:
        # 一个可访问的库都没有：直接返回空。
        # 这里绝对不能"省略 filter 去搜全库"——那就是越权。
        logger.info("检索范围为空，直接返回 query=%r", query[:50])
        return {
            "query": query, "top_k": top_k, "searched_kb_ids": [], "results": [],
            "reranked": False, "rerank_skipped_reason": RERANK_SKIP_NO_SCOPE,
            "candidate_k": 0, "skipped_orphans": 0, "dropped_non_current": 0,
        }

    use_rerank = bool(rerank) and settings.RAG_RERANK_ENABLED
    skip_reason = None if use_rerank else RERANK_SKIP_DISABLED
    candidate_k = max(top_k, settings.RAG_CANDIDATE_K) if use_rerank else top_k

    vector_hits = _vector_retriever.retrieve(db, query, scope, candidate_k)

    # ---- 关键词路（混合检索）：经由 RetrieverBackend 扩展口调用 ----
    keyword_hits: list[vector_store.SearchHit] = []
    if settings.RAG_HYBRID_ENABLED:
        keyword_hits = _keyword_retriever.retrieve(db, query, scope, settings.RAG_KEYWORD_K)

    # RRF 融合两路名次，再统一截到候选预算 ——
    # 两路各召回 20 条，融合后**仍只 20 条进重排**（成本与纯向量一致），
    # 但"谁能进这 20 条"由两条路共同决定（关键词排前面的不再被向量路挤掉）。
    fused_order = rrf_merge(
        [[h.chunk_id for h in vector_hits], [h.chunk_id for h in keyword_hits]]
    )[:candidate_k]

    # 分数口径：向量路的命中保留**余弦相似度**（有"相似度"语义）；只有关键词路命中的
    # 用覆盖率分数（0~1，与余弦同量纲）。所以向量路优先，setdefault 保序不覆盖。
    hit_map: dict[int, vector_store.SearchHit] = {h.chunk_id: h for h in vector_hits}
    for h in keyword_hits:
        hit_map.setdefault(h.chunk_id, h)
    fused_hits = [hit_map[cid] for cid, _ in fused_order if cid in hit_map]

    results, skipped_orphans, dropped_non_current = _hydrate(db, fused_hits)

    # 给每条结果标**召回来源**（vector / keyword / both）—— 两条路的分数语义不同：
    # 仅关键词命中的 score 是词项覆盖率，不是余弦相似度；展示层据此把这类显示为
    # 「关键词匹配」而不是「相似度」。放在重排**之前**：_apply_rerank 是 dict 拷贝，
    # 标注会跟着走（它描述的是"哪条路召回了它"，与排序无关）。
    vector_ids = {h.chunk_id for h in vector_hits}
    keyword_ids = {h.chunk_id for h in keyword_hits}
    for r in results:
        in_vector = r["chunk_id"] in vector_ids
        in_keyword = r["chunk_id"] in keyword_ids
        r["retrieval_path"] = (
            "both" if in_vector and in_keyword else ("keyword" if in_keyword else "vector")
        )

    reranked = False
    if use_rerank:
        if len(results) > 1:
            results, skip_reason = _apply_rerank(query, results, top_k)
            reranked = skip_reason is None
        else:
            # 只有一条（或没有）就无所谓排序，不必白花一次重排调用
            skip_reason = RERANK_SKIP_SINGLE
    results = results[:top_k]

    # 顺手把**分数分布**打进日志：RAG 要不要相似度阈值（RAG_MIN_SCORE）现在定不了
    # —— 样本太少，设高了会漏掉本该命中的资料，比噪声更糟。先攒数据，
    # 攒够一批「问题 -> 命中分数」再回来看分布。一行日志，不建表、不落库。
    # hybrid= 后是两路各自的原始命中数（融合前）——"为什么结果变了"看这里。
    logger.info(
        "检索 user=%s scope=%s hybrid=%s 向量/关键词=%s/%s 候选=%s hits=%s reranked=%s "
        "跳过的孤儿=%s 丢弃的非现行=%s top_scores=%s",
        user.username, "ALL" if scope is None else scope,
        settings.RAG_HYBRID_ENABLED, len(vector_hits), len(keyword_hits),
        candidate_k, len(results), reranked, skipped_orphans, dropped_non_current,
        "/".join("%.3f" % r["score"] for r in results[:5]) or "-",
    )
    return {
        "query": query,
        "top_k": top_k,
        "searched_kb_ids": scope,
        "results": results,
        "reranked": reranked,
        # 没重排时给出原因（disabled / no_scope / single_candidate / failed）
        "rerank_skipped_reason": skip_reason,
        # 因为 Milvus 里残留孤儿而被跳过的条数：不为 0 说明检索结果被"吃掉"了几条
        "skipped_orphans": skipped_orphans,
        # 命中了但被时效挡掉的条数：不为 0 说明"库里其实有答案，只是那份不可信了"。
        # 和孤儿数分开是因为排查方向完全不同（清理没跑完 vs 内容治理）。
        "dropped_non_current": dropped_non_current,
        "candidate_k": candidate_k,
    }


# ==================== 自检与修复 ====================


def _orphan_kb_ids(db: Session) -> list[int]:
    """Milvus 里还有、MySQL 里已经没有的知识库 id。

    正常链路不该产生它们（删文档 / 删知识库都会同步清向量），
    出现就说明有一次清理没成功 —— 比如删的时候 Milvus 正好连不上（那条路径是吞异常的）。
    """
    known = {kb.id for kb in knowledge_repository.list_all(db)}
    return sorted(k for k in vector_store.list_kb_ids() if k not in known)


def self_check(db: Session) -> dict:
    """向量库自检。

    给管理员的运维接口用。**刻意不返回 Milvus 的地址** ——
    那是内网拓扑信息，要排查连接问题看服务端日志就够了（get_client 里已经打了）。

    🔴 每个读数**单独取、单独记失败原因**。旧实现把读失败压成 0/[]（`count()`
    吞异常返回 0），于是"读不到"和"真的是空的"在界面上完全一样 ——
    一次集合未加载就被报成"向量总数 0、3 篇文档全缺向量"，把人引去重灌数据，
    而数据其实一条都没少（2026-10-14 实测绕了这一圈才定位到真因）。
    现在这两件事是分开的：`read_errors` 非空 → 结论不可信；`visibility` 才是要看的那句人话。
    """
    try:
        info = vector_store.health()
    except AppException as exc:
        return {"available": False, "reason": exc.message}

    read_errors: dict[str, str] = {}

    def _read(name: str, fn, fallback):
        """取一个读数；失败就记下来并返回 fallback（None 表示"不知道"）。"""
        try:
            return fn()
        except AppException as exc:
            read_errors[name] = exc.message
            logger.warning("向量自检读数失败 %s err=%s", name, exc.message)
            return None

    visible = _read("vector_count", vector_store.count, None)
    # stored_rows 来自服务端元数据，**含已删除但尚未压缩的行**，所以它只用来判
    # "有没有数据"，绝不和 visible 比相等（实测见过 stored=27 / visible=10）。
    stored = _read("stored_rows", vector_store.stats_row_count, None)
    kb_ids = _read("kb_ids", vector_store.list_kb_ids, None)
    indexed_ids = _read("document_ids", vector_store.list_document_ids, None)

    orphans: list[int] | None = None
    orphan_count: int | None = None
    if kb_ids is not None:
        known = {kb.id for kb in knowledge_repository.list_all(db)}
        orphans = sorted(k for k in kb_ids if k not in known)
        orphan_count = sum(
            _read("orphan_count_%s" % k, lambda k=k: vector_store.count([k]), 0) or 0
            for k in orphans
        )

    missing = _documents_without_vectors(db, indexed_ids)
    expected = _expected_chunk_count(db)
    visibility, hint = _visibility_verdict(visible, stored, expected, read_errors)
    kw_verdict, kw_hint, kw_terms = _keyword_path_check(db)

    return {
        "available": True,
        "server_version": info["server_version"],
        "collection": info["collection"],
        "collection_exists": info["collection_exists"],
        "collections": info["collections"],
        "vector_count": visible,
        "kb_ids_in_vector_store": kb_ids,
        "orphan_kb_ids": orphans,
        "orphan_vector_count": orphan_count,
        # 与孤儿向量配对的反向问题：文档处理好了，但一条向量都没有 → 永远检索不到
        # （None = 读不到，不当成"全缺"）
        "documents_without_vectors": None if missing is None else len(missing),
        "documents_without_vectors_sample": (missing or [])[:10],
        # ---- 新增：把"数据在不在"和"读不读得到"分开说清楚 ----
        "stored_rows": stored,
        "expected_chunks": expected,
        "visibility": visibility,
        "visibility_hint": hint,
        # ---- 关键词路（MySQL FULLTEXT）可用性 ----
        # 向量路与关键词路是两个独立的存储，任何一条静默失效都会把混合检索变成单路，
        # 而 `/health` 只证明"连得上"，证明不了"索引查得出来"。
        "keyword_path": kw_verdict,
        "keyword_path_hint": kw_hint,
        # 探过的词必须一起给：管理员要能自己复跑一遍这条查询来复核结论
        "keyword_path_probe_terms": kw_terms,
        "read_errors": read_errors or None,
        # 同一个 Milvus 里结构不属于本应用的集合（永远不会被检索用到，但容易看成"有数据"）
        "foreign_collections": _read("foreign_collections", vector_store.foreign_collections, None),
    }


def _expected_chunk_count(db: Session) -> int:
    """MySQL 侧"应该有的向量条数" = 所有已完成文档的切块数之和。

    直接走 SQL 聚合 `SUM(chunk_count)`，避免把全表 Document ORM 及关联表加载进内存。
    """
    return int(
        db.scalar(
            select(func.coalesce(func.sum(Document.chunk_count), 0)).where(
                Document.status == STATUS_COMPLETED
            )
        )
        or 0
    )


def _visibility_verdict(
    visible: int | None, stored: int | None, expected: int, errors: dict[str, str]
) -> tuple[str, str]:
    """把三个读数合成一句结论。返回 `(visibility, visibility_hint)`。

    visibility ∈ {ok, partial, missing, not_visible, empty, unknown}
    """
    if errors:
        return "unknown", "有指标读取失败（%s），下面的数字不可信 —— 先确认 Milvus 是否可用" % (
            "、".join(errors)
        )
    if visible == 0 and expected > 0:
        if stored:
            # 这一条就是 2026-10-14 那个现象的名字：数据在库里，检索就是读不到
            return "not_visible", (
                "向量在（服务端记着 %s 行），但检索一条都读不到 —— 集合未加载或未落盘。"
                "重新向量化能临时恢复，根治要在 Milvus 侧 flush + load" % stored
            )
        return "missing", (
            "%s 个切块还没有对应向量，这些文档检索不到 —— 去「文档管理」点批量向量化" % expected
        )
    if visible == 0 and expected == 0:
        return "empty", "还没有已处理完成的文档被向量化（这是正常起点）"
    if visible < expected:
        return "partial", (
            "检索可见 %s 条，按切块数应有 %s 条 —— 差额通常是文档重跑后留下的旧块" % (visible, expected)
        )
    return "ok", "向量条数与切块数一致，检索可读"


# ==================== 关键词路（MySQL FULLTEXT）可用性 ====================


PROBE_TERM_LIMIT = 3


def _probe_keyword_terms(db: Session) -> list[str]:
    """从**已完成且现行**的块里选出一批探针词，供两条召回路对账。

    探针词取自库里真实存在的正文，而不是写死一个词 —— 写死的词可能根本不在客户的
    文档里，那时字面路也是 0 行，自检就永远只能报 empty（等于没有这项检查）。

    取正文最长的那一块：提词器会滤掉单字与停用词（`keyword.extract_keywords`），
    短块常常一个合规词都提不出来。

    ⚠️ 口径必须和检索路一致（completed + 现行）：`search_by_keywords` 只认这两条，
    探针若用处理中的块，两条路都会回 0 行 —— 索引坏没坏都报成 empty，检查就瞎了。
    """
    chunk = db.execute(
        select(DocumentChunk)
        .join(Document, Document.id == DocumentChunk.document_id)
        .where(Document.status == STATUS_COMPLETED)
        .where(current_document_condition())
        .order_by(DocumentChunk.char_count.desc())
        .limit(1)
    ).scalar_one_or_none()
    if chunk is None:
        return []
    return keyword.extract_keywords(chunk.content, limit=PROBE_TERM_LIMIT)


def _compare_keyword_paths(db: Session, terms: list[str]) -> tuple[int, int] | None:
    """两条召回路各回多少行。返回 None = 当前方言没有 FULLTEXT 路，无从比较。"""
    if not terms:
        return None
    return document_chunk_repository.keyword_recall_divergence(db, terms)


def _keyword_verdict(
    term_count: int | None, like_rows: int, fulltext_rows: int
) -> tuple[str, str]:
    """把对账结果合成一句结论。返回 `(keyword_path, keyword_path_hint)`。

    keyword_path ∈ {ok, not_usable, empty, unknown}
    （`probe_failed` 由 `_keyword_path_check` 直接给出 —— 它不是对账结果，是压根没对上。）

    只看「字面路有、FULLTEXT 路空」这一种分歧 —— 反过来（FULLTEXT 多召回）不是故障，
    那正是 ngram 会带回 2-gram 噪声块、所以要靠命中词数过滤的已知行为。
    """
    if term_count is None:
        return "unknown", (
            "没有可比的第二条召回路：当前数据库方言不是 MySQL，没有 FULLTEXT 索引，"
            "本项自检不适用（不代表线上也如此）"
        )
    if like_rows == 0:
        return "empty", (
            f"探针词 {term_count} 个在字面路上也召回 0 行，因此**不能证明** FULLTEXT 索引可用 —— "
            "库里可能没有已解析完成的文档"
        )
    if fulltext_rows == 0:
        # 这一条就是 2026-10-27 事故的名字。处置写清楚，别让人去重灌向量：
        # 向量路与这条故障无关，重灌只会浪费时间。
        return "not_usable", (
            f"字面路用 {term_count} 个探针词召回 {like_rows} 行，FULLTEXT 路一条都不回 —— "
            "索引与基表失配（多见于 MySQL 服务停启之后）。此时混合检索已静默退化成向量单路。"
            "重建索引即可恢复：OPTIMIZE TABLE document_chunks"
        )
    return "ok", (
        f"探针词 {term_count} 个：字面路 {like_rows} 行 / FULLTEXT 路 {fulltext_rows} 行，"
        "关键词路可用"
    )


def _keyword_path_check(db: Session) -> tuple[str, str, list[str]]:
    """跑一次关键词路探测，返回 `(verdict, hint, 探过的词)`。

    🔴 这里**自己吞异常**：FULLTEXT 索引不存在时 MySQL 直接报错（1191）而不是返回空，
    而这张卡还要报向量路的数字 —— 一个读数失败不该把整张卡打死（与 `_read` 同一个约定）。
    原始错误进 hint 而不是被我换成一句猜测：「索引没建」和「索引失配」的处置完全不同
    （补迁移 vs OPTIMIZE），错误原文本身就是最好的线索。
    """
    try:
        terms = _probe_keyword_terms(db)
        counts = _compare_keyword_paths(db, terms)
    except Exception as e:  # noqa: BLE001 — 自检的一个读数，失败也要出结论
        # 只取错误摘要：SQLAlchemy 的消息是「异常类型 + 错误码 + [SQL: 原文] + 文档链接」，
        # 后两段对管理员没有诊断价值，却把查询原文送进了接口响应。
        detail = " ".join(str(e).split(" [SQL:", 1)[0].split("\n", 1)[0].split())[:200]
        logger.warning("关键词路自检失败: %s", detail)
        return "probe_failed", f"关键词路自检没能跑完：{detail}", []

    if counts is None:
        # 提不出探针词（库里没有已完成的块）与「方言没有 FULLTEXT 路」是两件事，
        # 前者报 empty、后者报 unknown —— 混成一个值就分不出「没数据」和「没法测」。
        if terms:
            return (*_keyword_verdict(None, 0, 0), terms)
        return (*_keyword_verdict(0, 0, 0), terms)
    return (*_keyword_verdict(len(terms), counts[0], counts[1]), terms)


def _documents_without_vectors(db: Session, indexed_ids: list[int] | None) -> list[dict] | None:
    """已处理完成、却一条向量都没有的文档。

    这是孤儿向量的**镜像问题**：
      · 孤儿向量 = 向量多出来了 → 白占 top_k 名额，让用户的检索结果变少
      · 向量缺失 = 向量少了     → 文档**根本检索不到**，答案里永远引用不到它
    两种都会静默改变检索结果，而 `documents` 表里没有任何向量相关字段，
    从文档列表和接口上都看不出来 —— 所以放进维护接口，让管理员能查。

    `indexed_ids` 由调用方读一次传进来（**不在这里读**）：读不到时必须报"不知道"
    而不是把全部文档算成缺 —— 那正是旧实现误导人的地方。返回 None 表示无法判断。

    代价说清楚：它要把 Milvus 里出现过的 document_id 都取回来（去重），
    数据量大时开销高，因此**只挂在维护接口上，不进请求链路**。
    """
    if indexed_ids is None:
        return None
    indexed = set(indexed_ids)
    # 只投影三列（不加载 ORM 关联 knowledge_base / uploader），避免大库自检把整表对象拽进内存
    rows = db.execute(
        select(Document.id, Document.filename, Document.knowledge_base_id)
        .where(Document.status == STATUS_COMPLETED)
        .order_by(Document.id.desc())
    ).all()
    missing: list[dict] = []
    for doc_id, filename, kb_id in rows:
        if doc_id not in indexed:
            missing.append(
                {
                    "id": doc_id,
                    "filename": filename,
                    "knowledge_base_id": kb_id,
                }
            )
    return missing


def purge_orphans(db: Session) -> dict:
    """清掉孤儿向量（所属知识库已经不存在的那些）。

    只删"MySQL 里查不到这个 kb_id"的向量，不会碰任何仍然有效的知识库。
    """
    orphans = _orphan_kb_ids(db)
    removed = 0
    for kb_id in orphans:
        removed += vector_store.delete_by_kb(kb_id)
    # 一次删除只 flush 一次（循环里逐条 flush 会把一个运维操作放大成 N 次服务端等待）
    flushed = vector_store.flush() if removed else True
    logger.info("孤儿向量清理 kb_ids=%s removed=%s flushed=%s", orphans, removed, flushed)
    return {"orphan_kb_ids": orphans, "removed": removed, "flushed": flushed}
