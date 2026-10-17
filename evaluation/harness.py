"""评测执行器：把语料灌进一个独立库，然后走**产品自己的检索链路**取结果。

刻意不重写一套检索 —— 那样评测的就不是线上那条路了。唯一的替身是"这台机器上
没有的东西"（Milvus 与 embedding API），而且只替向量那一路，关键词路、融合、
`_hydrate` 的时效复核全部是真的。

分层与运行条件：

  Tier 1a  本文件的 `run_tier1a`：SQLite + 关键词路，零外部依赖，任何人 clone 就能跑。
  Tier 1b  需要 `EMBEDDING_API_KEY` + 可达的 Milvus（见 `evaluation/README.md` 的状态表）。
"""

from __future__ import annotations

from datetime import datetime
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import settings
from app.core.security import hash_password
from app.db.base import Base
from app.models import KnowledgeBase, Role, User
from app.models.document import STATUS_COMPLETED
from app.rag import embedding, splitter, vector_store
from app.repositories import document_chunk_repository, document_repository
from app.services import vector_service
from evaluation import dataset, metrics

EVAL_KB_NAME = "评测语料库"
EVAL_USERNAME = "evalbot"

# 语料的时效设定。这就是 freshness / no_answer 类用例的"地面 truth"：
# 没有它，评测集里那份 2023 版和礼品卡规则就只是两份普通文档，
# 泄漏与拒答根本无从判定。
SUPERSEDED_BY = {"travel-expense-2023": "travel-expense-2024"}
RETIRED = {"gift-card-retired": datetime(2025, 12, 31)}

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
