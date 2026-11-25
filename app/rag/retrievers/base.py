"""多路检索扩展契约（RetrieverBackend）与内置双路实现。

未来接入 Elasticsearch BM25、GraphRAG 或第三方检索引擎时，只需实现 `RetrieverBackend`
并注册进融合器，无需改写权限过滤、时效复核、重排与引用溯源链路。
"""

from typing import Protocol, runtime_checkable

from sqlalchemy.orm import Session

from app.rag import embedding, vector_store


@runtime_checkable
class RetrieverBackend(Protocol):
    """单路召回后端协议。"""

    name: str

    def retrieve(
        self,
        db: Session,
        query: str,
        scope: list[int] | None,
        limit: int,
    ) -> list[vector_store.SearchHit]:
        ...


class MilvusVectorRetriever:
    """Milvus 稠密向量召回实现。"""

    name = "vector"

    def retrieve(
        self,
        db: Session,
        query: str,
        scope: list[int] | None,
        limit: int,
    ) -> list[vector_store.SearchHit]:
        vec = embedding.embed_query(query)
        return vector_store.search(vec, scope, limit)


class MySQLKeywordRetriever:
    """jieba 动态领域词 + MySQL FULLTEXT/LIKE 关键词召回实现。"""

    name = "keyword"

    def retrieve(
        self,
        db: Session,
        query: str,
        scope: list[int] | None,
        limit: int,
    ) -> list[vector_store.SearchHit]:
        from app.services import vector_service

        return vector_service._keyword_recall(db, query, scope, limit)
