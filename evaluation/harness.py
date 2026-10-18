"""评测执行器：把语料灌进一个独立库，然后走**产品自己的检索链路**取结果。

刻意不重写一套检索 —— 那样评测的就不是线上那条路了。唯一的替身是"这台机器上
没有的东西"（Milvus 与 embedding API），而且只替向量那一路，关键词路、融合、
`_hydrate` 的时效复核全部是真的。

分层与运行条件：

  Tier 1a  本文件的 `run_tier1a`：SQLite + 关键词路，零外部依赖，任何人 clone 就能跑。
  Tier 1b  需要 `EMBEDDING_API_KEY` + 可达的 Milvus（见 `evaluation/README.md` 的状态表）。
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings
from app.core.security import hash_password
from app.db.base import Base
from app.models import Document, DocumentChunk, KnowledgeBase, Role, User
from app.models.document import STATUS_COMPLETED
from app.rag import embedding, splitter, vector_store
from app.rag.vector_store import ChunkVector
from app.repositories import document_chunk_repository, document_repository
from app.services import vector_service
from evaluation import dataset, metrics

EVAL_KB_NAME = "评测语料库"
EVAL_USERNAME = "evalbot"

# 语料的时效设定。这就是 freshness / no_answer 类用例的"地面 truth"：
# 没有它，评测集里那份 2023 版和礼品卡规则就只是两份普通文档，
# 泄漏与拒答根本无从判定。
# 扩容后又加了一对取代关系与一份废止件 —— 泄漏门禁的材料必须跟着变多，
# 否则"库大了 4 倍而非法文档还是 2 份"，门禁的检出概率被稀释，数字会假好看。
SUPERSEDED_BY = {
    "travel-expense-2023": "travel-expense-2024",
    "procurement-2022": "procurement",
}
RETIRED = {
    "gift-card-retired": datetime(2025, 12, 31),
    "remote-work-pilot": datetime(2023, 12, 31),
}

# 结果里的 document_name 带扩展名，构造时统一加上，避免两边字符串对不上
NON_CURRENT_FILENAMES = frozenset(
    {f"{n}.md" for n in list(SUPERSEDED_BY) + list(RETIRED)}
)


def build_session_factory():
    """独立的内存 SQLite —— 不碰开发库，也不碰 `tests/conftest.py` 那个测试库。"""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False)


def ingest(session_factory) -> dict[str, int]:
    """把 `corpus/` 灌成"一个库 + 若干文档 + 切块"，并打上时效标记。

    切块走真实的 `splitter.split_text`，标记走真实的 `document_repository`
    —— 换掉这两处，评测量的就不是产品行为而是本文件自己写的简化版。
    """
    with session_factory() as db:
        role = Role(code="admin", name="管理员", description="评测用")
        db.add(role)
        db.flush()
        admin = User(
            username=EVAL_USERNAME, email=f"{EVAL_USERNAME}@local",
            password_hash=hash_password("eval-only"), role_id=role.id,
        )
        db.add(admin)
        db.flush()
        kb = KnowledgeBase(name=EVAL_KB_NAME, owner_id=admin.id, is_public=True)
        db.add(kb)
        db.flush()
        kb_id = kb.id

        doc_ids: dict[str, int] = {}
        for path in dataset.corpus_files():
            text = path.read_text(encoding="utf-8")
            doc = document_repository.create(
                db,
                knowledge_base_id=kb_id, uploader_id=admin.id,
                filename=path.name, stored_name=path.name,
                file_path=f"/evaluation/{path.name}", file_type=path.suffix.lstrip("."),
                file_size=len(text.encode("utf-8")),
            )
            pieces = splitter.split_text(
                text, settings.CHUNK_SIZE, settings.CHUNK_OVERLAP
            )
            document_chunk_repository.bulk_create(
                db, doc.id, [(i, None, p) for i, p in enumerate(pieces)]
            )
            doc.status = STATUS_COMPLETED
            doc.chunk_count = len(pieces)
            doc.char_count = sum(len(p) for p in pieces)
            doc_ids[path.stem] = doc.id

        # 时效标记放在全部文档建好之后：取代关系要两边都在表里才指得对
        for old, new in SUPERSEDED_BY.items():
            document_repository.mark_superseded(
                db, old_id=doc_ids[old], by_id=doc_ids[new]
            )
        for name, when in RETIRED.items():
            document_repository.mark_retired(db, document_id=doc_ids[name], when=when)

        db.commit()
        return doc_ids


def _retrieve(db: Session, user: User, query: str, k: int) -> list[dict]:
    """走 `vector_service.search`，只把这台机器上没有的那一路替掉。

    替身范围刻意缩到最小：`embed_query` 与 `vector_store.search`（返回空向量路）。
    关键词路、RRF 融合、`_hydrate` 的权限与时效复核、重排开关判断 —— 全是真的。
    所以 Tier 1a 的数字要读成"**关键词路的** recall@k"，不是"混合检索的 recall@k"。
    """
    with (
        patch.object(embedding, "embed_query", lambda q: [0.0] * settings.EMBEDDING_DIM),
        patch.object(vector_store, "search", lambda vec, scope, limit: []),
    ):
        out = vector_service.search(db, user, query, top_k=k, rerank=False)
    return out["results"]


def run_tier1a(k: int = 5) -> dict:
    """跑 Tier 1a，返回 `metrics.evaluate` 的结果（外加几行自报家门）。"""
    session_factory = build_session_factory()
    ingest(session_factory)

    cases = list(dataset.cases())
    with session_factory() as db:
        user = db.scalar(select(User).where(User.username == EVAL_USERNAME))
        assert user is not None, "ingest 没建出评测账号"
        retrieved = {c["id"]: _retrieve(db, user, c["question"], k) for c in cases}

    result = metrics.evaluate(
        cases, retrieved, k=k, non_current_docs=NON_CURRENT_FILENAMES
    )
    result["tier"] = "1a"
    result["engine"] = "sqlite + keyword path only"
    result["corpus_docs"] = len(dataset.corpus_names())
    return result


# ==================== Tier 1b：真向量路 ====================

# 评测专用的 Milvus 集合名。**不能**用生产那个：评测的 chunk_id 是内存 SQLite 自己发的、
# 从 1 开始，而生产集合里 id=1 属于某份真实文档 —— `upsert` 按主键覆盖，
# 同名就等于"跑一次评测悄悄改掉一批生产向量"。换名比"小心点"便宜，也测得住。
EVAL_COLLECTION = "document_chunks_eval"

# 四臂：走没走关键词路 × 重排开没开。
# 少了任何一臂，"混合检索"和"精排"这两条主张就各有一半没人量过。
ARMS = (
    ("vector", False, False),
    ("vector+rerank", False, True),
    ("hybrid", True, False),
    ("hybrid+rerank", True, True),
)
PRIMARY_ARM = "hybrid+rerank"      # 生产配置：报告与门禁都盯这一臂


@contextmanager
def _eval_collection():
    """临时把 Milvus 集合名换成评测专用的那个（vector_store 全部函数都读这个配置）。"""
    with patch.object(settings, "MILVUS_COLLECTION", EVAL_COLLECTION):
        yield


def embed_corpus(session_factory) -> int:
    """用真 bge-m3 把评测 chunk 灌进评测集合，返回写入条数。

    先按 kb 删一遍再写：每次 `ingest` 都是一座全新的内存库、一批全新的 chunk_id，
    不清的话上一轮的向量会留在集合里 —— 它们回库取正文时必然取不到（那块 SQLite 已经没了），
    于是变成占名额的孤儿，把 recall 拉低成"看起来检索变差了"。
    """
    with session_factory() as db:
        rows = list(db.execute(
            select(DocumentChunk, Document.knowledge_base_id)
            .join(Document, Document.id == DocumentChunk.document_id)
            .where(Document.status == STATUS_COMPLETED)
            .order_by(DocumentChunk.id)
        ))
    if not rows:
        return 0

    vectors = embedding.embed_texts([chunk.content for chunk, _kb in rows])
    to_write = [
        ChunkVector(
            chunk_id=chunk.id,
            document_id=chunk.document_id,
            knowledge_base_id=kb_id,
            page_number=chunk.page_number,
            vector=vec,
        )
        for (chunk, kb_id), vec in zip(rows, vectors)
    ]
    with _eval_collection():
        vector_store.ensure_collection()
        for kb_id in sorted({kb for _c, kb in rows}):
            vector_store.delete_by_kb(kb_id)
        written = vector_store.upsert(to_write)
        vector_store.flush()
    return written


def _retrieve_real(db: Session, user: User, query: str, k: int, hybrid: bool, rerank: bool):
    """走真实链路取结果，只切换"混合"和"重排"两个开关。

    `RAG_RERANK_ENABLED` 显式打开是必要的：`search()` 里实际重排的判据是
    `rerank and RAG_RERANK_ENABLED`，如果环境里它是 false，"开重排"那一臂会静默退化成
    "和不开一模一样" —— 两臂数字相等，然后有人会说"重排没有收益"。
    """
    with (
        patch.object(settings, "RAG_HYBRID_ENABLED", hybrid),
        patch.object(settings, "RAG_RERANK_ENABLED", True),
    ):
        out = vector_service.search(db, user, query, top_k=k, rerank=rerank)
    return out["results"], out


def _skipped(reason: str) -> dict:
    """没 key / 没 Milvus 时的返回：**skipped + 指标 None**，不是 0。

    给 0 会让"没测"在报告里长得像"检索很差"，而门禁会因为一个 0 去拦一次没发生的评测。
    """
    return {
        "tier": "1b", "skipped": reason, "engine": None, "arms": {},
        "recall_at_k": None, "mrr": None, "per_category": {}, "samples": {},
        "retired_leak_count": None, "retired_leaks": [], "misses": [],
    }


def run_tier1b(k: int = 5) -> dict:
    """跑 Tier 1b 四臂，返回主臂指标 + `arms` 里全部四组。"""
    if not settings.EMBEDDING_API_KEY:
        return _skipped("未配置 EMBEDDING_API_KEY —— 造不出向量，Tier 1b 全部未测")

    from app.core.exceptions import AppException

    session_factory = build_session_factory()
    ingest(session_factory)
    try:
        written = embed_corpus(session_factory)
    except AppException as exc:
        return _skipped(f"Milvus / embedding 不可达：{exc.message}")
    if not written:
        return _skipped("一条向量都没写进去（语料没切块？），Tier 1b 全部未测")

    cases = list(dataset.cases())
    arms: dict[str, dict] = {}
    # 🔴 取结果也必须套在 `_eval_collection()` 里。只在写入时切换的话，
    # 四臂查的是生产集合（评测向量根本没写进去），`vector` 臂 recall 会全 0，
    # 而 hybrid 臂靠关键词路照样拿满分 —— 于是"向量路没用"这个假结论就诞生了。
    with session_factory() as db, _eval_collection():
        user = db.scalar(select(User).where(User.username == EVAL_USERNAME))
        for name, hybrid, rerank in ARMS:
            retrieved = {}
            reran_any = False
            for case in cases:
                results, out = _retrieve_real(db, user, case["question"], k, hybrid, rerank)
                retrieved[case["id"]] = results
                reran_any = reran_any or bool(out.get("reranked"))
            result = metrics.evaluate(
                cases, retrieved, k=k, non_current_docs=NON_CURRENT_FILENAMES
            )
            # 同一批检索结果按不同名次深度再判一遍 —— 不额外花钱（结果已按名次排序，
            # `evaluate` 只是截前 kk 名）。为什么必须带这个：24 个块的库里 k=5 等于
            # 覆盖全库 21%，四臂 recall@5 全是 1.0 —— 一个不可能失败的测试不算度量。
            # 有鉴别力的数是 recall@1。
            result["recall_by_k"] = {
                str(kk): metrics.evaluate(cases, retrieved, k=kk)["recall_at_k"]
                for kk in (1, 3, k)
            }
            result["arm"] = name
            # 这一臂到底有没有真的重排：只看开关会骗人（上游失败会自动降级）
            result["rerank_actually_ran"] = reran_any
            arms[name] = result

    primary = arms[PRIMARY_ARM]
    out = dict(primary)
    out.update({
        "tier": "1b",
        "skipped": None,
        "arms": arms,
        "engine": {
            "vector_path": "real milvus" if written else "none",
            "keyword_path": "sqlite like (不是 MySQL ngram FULLTEXT)",
            "collection": EVAL_COLLECTION,
            "embedding_model": settings.EMBEDDING_MODEL,
            "vectors_written": written,
            "rerank_model": settings.RERANK_MODEL,
        },
    })
    return out


if __name__ == "__main__":
    data = run_tier1a()
    print(
        "Tier 1a  recall@5={recall_at_k}  MRR={mrr}  "
        "非现行泄漏={retired_leak_count}  样本(判命中/该拒答)={s[graded]}/{s[refusal]}".format(
            **data, s=data["samples"]
        )
    )
    for cat, v in data["per_category"].items():
        print(f"  {cat:<16} recall@5={v['recall_at_k']}  n={v['n']}")
    for m in data["misses"]:
        print(f"  MISS {m['id']} [{m['category']}] {m['question']} -> {m['top_docs']}")
