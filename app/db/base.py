from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """所有 ORM 模型的父类。Phase 2 的 Role/User 会继承它。"""

    pass


# ==================== autogenerate 无法往返的对象 ====================
#
# `ix_document_chunks_content_ft` 是关键词路的 FULLTEXT 索引，由迁移 d9e4f1a2b3c5
# 用裸 SQL 建的：`CREATE FULLTEXT INDEX ... WITH PARSER ngram`。
# 它不能声明进模型 —— SQLAlchemy 反射拿不到 `WITH PARSER`，声明了比对结果反而更错。
#
# 但**必须**在这里排除它，理由不是"让测试变绿"：`compare_metadata` 会把"库里有、
# 模型没有"的索引判成待删除对象，于是任何人跑一次
# `alembic revision --autogenerate`，生成的迁移里就会带一句 `drop_index`，
# 关键词路的中文分词索引被静默删掉，而召回只是变差、不会报错。
#
# 这个列表被**两处**共用（`migrations/env.py` 与 drift 检查用例）。
# 两边各写一份的话，将来加第二个特殊对象时必然漏一处 —— 而漏的那一处正是事故本身。
AUTOGENERATE_EXCLUDED: frozenset[tuple[str, str]] = frozenset({
    ("index", "ix_document_chunks_content_ft"),
})


def include_object(obj, name, type_, reflected, compare_to) -> bool:
    """alembic 的 `include_object` 回调：排除上面那批对象，不参与比对也不生成 DDL。"""
    return (type_, name) not in AUTOGENERATE_EXCLUDED
