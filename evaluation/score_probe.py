"""分数分布探针 —— 给「RAG 要不要一个相似度阈值」收集**带标签**的分数。

## 为什么单独写一个模块

`vector_service.search()` 里已经有一条日志在攒 `top_scores=`（见 `vector_service.py`
第 427-438 行），那条注释写着"先攒数据，攒够一批『问题 -> 命中分数』再回来看分布"。
但它攒的是**没有标签**的分数：日志知道某条 query 得了多少分，不知道这条 query
**库里到底有没有答案**。而阈值是否可行，全看"有答案的问句最低得几分"与
"没答案的问句最高得几分"能不能分开 —— 没有标签，这组对比根本不存在。

生产流量也没法补上这个标签：用户问了、库里没有，这件事系统无从判断
（`must_refuse` 是标注出来的，不是推出来的）。所以只能离线用评测集来量。

用例的标签是这样切的（三类，**不能混**）：

- `pos` —— 正样本，`expect` 非空：语料里确定有答案。
- `neg` —— 负样本，`category == "no_answer"`：语料里确定没有答案。
  这个"没有"是**验证过的**事实而不是标注者的猜测 ——
  `tests/test_eval_dataset.py` 守着"`forbid_terms` 必须在全语料零命中"，
  `must_refuse` 用例的 `expect` 必须为空。
- `trap` —— `must_refuse` 但不是 `no_answer`（现有 3 条都属 `freshness`）：
  **库里明明有**那份文档，只是已废止/被取代。这类**绝不能算进负样本** ——
  它们是被 `_hydrate` 的时效复核挡掉的，与分数无关，而且分数天然很高
  （检索确实命中了），混进去会把阈值算得虚高。

## 🔴 三种分数语义，必须分层看

`r["score"]` 不是同一个量，`vector_service.py` 第 404-415 行自己就标了出来：

| `retrieval_path` | score 是什么 | 典型量级 |
|---|---|---|
| `vector` / `both` | bge-m3 余弦相似度 | 0.4 ~ 0.9 |
| `keyword` | jieba 词项覆盖率 `命中词数 / 提词总数` | 离散值：1.0、0.5、0.667… |
| 重排生效后 | reranker 相关性分数 | 与上面两者都不同量纲 |

三者混在一个分位数里算出来的是混合物 —— 看起来像"信号很弱"，实际只是口径没对齐。
所以本模块**所有结论都按 `retrieval_path` 分层**，混合口径的数字只作对照、不作依据。

顺带一个直接后果：关键词路的覆盖率上限就是 1.0，而"提一个词、命中一个词"就是 1.0，
所以这一层的分数会**大量堆在 1.0**。任何低于 1.0 的阈值对它形同不存在 ——
这本身就是"一个全局阈值套在 `score` 上说不通"的原因之一。

## 为什么不连 Milvus

只把 `vector_store` 的**存储后端**换成进程内 dict，`vector_service.search()` 一行不改：
RRF 融合、jieba 关键词路、`_hydrate` 的权限与时效复核、重排开关判断全是真的，
embedding 也是真 bge-m3。这与 `harness._retrieve` 的替身原则一致 ——
那里是把向量路替成空以单独量关键词路，这里是把"存储"替成内存。

代价要写清楚：余弦由本模块的 `_MemoryStore.search` 算，不在 Milvus 里算。两边都是
COSINE（`vector_store.METRIC_TYPE`），数值应一致到浮点误差，但**这毕竟是一处实现
双份**。所以本模块只用于"量分布、看形状"，不作为门禁或回归测试的依据 ——
可复现的召回指标仍然归 Tier 1a / 1b。

用法::

    python -m evaluation.score_probe                 # 两个套件，三个臂，SQLite
    python -m evaluation.score_probe --backend mysql # 关键词路走生产全文检索
    python -m evaluation.score_probe --suite policy --k 3
"""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import select

from app.config import settings
from app.models.user import User
from app.rag import embedding, vector_store
from app.rag.vector_store import ChunkVector, SearchHit
from app.services import vector_service
from evaluation import dataset, harness, metrics

# 三个臂，覆盖两种分数口径：
#   vector         —— 纯向量，分数全是余弦（不看关键词路，最"干净"的一版）
#   hybrid         —— 生产检索配置，score 出现余弦 + 覆盖率两种
#   hybrid+rerank  —— 生产 chat 配置，score 变成 reranker 分（第三种口径）
ARMS = (
    ("vector", False, False),
    ("hybrid", True, False),
    ("hybrid+rerank", True, True),
)

LABEL_POS = "pos"
LABEL_NEG = "neg"
LABEL_TRAP = "trap"
LABEL_OTHER = "other"

# 给"可分/不可分"下结论的最低样本量（正负两组各自都要达到）。
# 3 是"最小值不再是单个样本本身"的最小值 —— n=1 时 min 就是那条样本，
# n=2 时 min 是两条里小的那条，一次参数变动就能让它翻面。
MIN_VERDICT_N = 3


# ==================== 内存向量后端 ====================


class _MemoryStore:
    """`vector_store` 存接口的内存版：upsert / clear / search。

    口径对齐 Milvus 那条路：`METRIC_TYPE` 是 COSINE，`search` 按分数降序截 top_k，
    `kb_ids=None` 表示不过滤（与 `build_kb_filter` 的约定一致），
    空列表则直接返回空 —— 那一条在 `vector_store.search` 里是**防越权**的硬检查，
    这里必须一样，否则探针会在"空范围"上量出一个生产不存在的分布。
    """

    def __init__(self) -> None:
        self.rows: dict[int, ChunkVector] = {}

    # ---- 写 ----
    def upsert(self, rows: list[ChunkVector]) -> int:
        for row in rows:
            self.rows[row.chunk_id] = row
        return len(rows)

    def clear(self, _collection: str) -> int:
        n = len(self.rows)
        self.rows.clear()
        return n

    # ---- 读 ----
    def search(
        self, vector: list[float], kb_ids: list[int] | None, top_k: int
    ) -> list[SearchHit]:
        if kb_ids is not None and not kb_ids:
            return []

        # 归一化只算一次：bge-m3 出来的向量通常已单位化，但**不依赖**这一点 ——
        # 依赖它的话，哪天换了模型没归一，余弦会退化成点积，分数集体偏大而没人知道。
        q_norm = sum(x * x for x in vector) ** 0.5 or 1.0
        scored: list[tuple[float, ChunkVector]] = []
        for row in self.rows.values():
            if kb_ids is not None and row.knowledge_base_id not in kb_ids:
                continue
            dot = 0.0
            for a, b in zip(vector, row.vector):
                dot += a * b
            r_norm = sum(x * x for x in row.vector) ** 0.5 or 1.0
            scored.append((dot / (q_norm * r_norm), row))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [
            SearchHit(
                chunk_id=row.chunk_id,
                document_id=row.document_id,
                knowledge_base_id=row.knowledge_base_id,
                page_number=row.page_number,
                score=score,
            )
            for score, row in scored[:top_k]
        ]


@contextmanager
def memory_vector_backend():
    """把 `vector_store` 换成内存后端，出的 `with` 就还原。

    只替这五个函数 —— 它们全是**存储**动作。打分、融合、复核一处都不碰。
    `flush` / `ensure_collection` 在内存里没有对应动作，直接空实现：
    这是"存储"的边界，不是"行为"的边界，替掉它们不会让测量结果偏离生产。
    """
    store = _MemoryStore()
    with (
        patch.object(vector_store, "ensure_collection", lambda: None),
        patch.object(vector_store, "flush", lambda *a, **k: True),
        patch.object(vector_store, "clear_collection", store.clear),
        patch.object(vector_store, "upsert", store.upsert),
        patch.object(vector_store, "search", store.search),
    ):
        yield store


@contextmanager
def cached_query_embedding():
    """同一个问句只向量化一次。

    三个臂跑的是同一批问句，不缓存就是三倍 embedding 调用，白花钱还慢。
    缓存只按问句字符串下键，不改任何值 —— 它影响的是成本，不是测量。
    """
    real = embedding.embed_query
    cache: dict[str, list[float]] = {}

    def cached(query: str) -> list[float]:
        if query not in cache:
            cache[query] = real(query)
        return cache[query]

    with patch.object(embedding, "embed_query", cached):
        yield cache


# ==================== 标签 ====================


def label_of(case: dict) -> str:
    """给一条用例打 `pos` / `neg` / `trap` / `other`。

    判定顺序**不能调**：`no_answer` 先判（它是唯一的真负样本），
    再判 `must_refuse`（剩下的 must_refuse 都是时效陷阱），最后才是正样本。
    顺序一换，`freshness` 那 3 条就会混进 `pos` 或 `neg`，两种错都会让结论偏。
    """
    if case.get("category") == "no_answer":
        return LABEL_NEG
    if case.get("must_refuse"):
        return LABEL_TRAP
    if case.get("expect"):
        return LABEL_POS
    # 既不该拒答、又没标注 expect：形状本身就有问题，单独归一类而不是塞进 pos 凑数
    return LABEL_OTHER


def _expected_stems(case: dict) -> set[str]:
    """`expect` 里的 `doc` 是不带扩展名的 stem，而检索结果里的 `document_name`
    带 `.md`。不对齐的话"命中了正确文档"会永远判成 False，负样本和正样本的分数
    会一起变成"没有一条命中" —— 那种分布看起来正常，其实什么都没测。"""
    return {e["doc"] for e in (case.get("expect") or []) if e.get("doc")}


# ==================== 采集 ====================


def probe_suite(
    s: dataset.Suite, k: int, backend: str | None
) -> list[dict]:
    """跑一个套件的全部断言，返回一条一条的原始记录。"""
    cases = list(s.cases())
    records: list[dict] = []

    with harness.eval_database(backend, s) as factory:
        with memory_vector_backend(), cached_query_embedding():
            written = harness.embed_corpus(factory, s.milvus_collection)
            if not written:
                raise RuntimeError(
                    f"套件 {s.name} 一条向量都没写进去（语料没切块？），无法测量"
                )

            with factory() as db:
                user = db.scalar(select(User).where(User.username == harness.EVAL_USERNAME))
                assert user is not None, "ingest 没建出评测账号"

                for arm_name, hybrid, rerank in ARMS:
                    for case in cases:
                        results, out = harness._retrieve_real(
                            db, user, case["question"], k, hybrid, rerank
                        )
                        expected = _expected_stems(case)
                        # 正样本"命中了吗"必须按 **quote 内容** 判，不能按文档名判。
                        # 理由（2026-11-21 实测，432 条正样本样本点里）：同一份文档常常
                        # 有 3~5 块同时被召回，其中只有一块装着标注证据。
                        #   · 两种口径给出**不同**分数的：100 条
                        #   · 文档级判"未命中" 6 条，引用级判"未命中" 30 条
                        # 文档级取的是"同名文档里分最高的那块"，那块的分数代表的是
                        # "这篇文档大方向上像"，不是"这段就是答案"；用它当正样本下界，
                        # 会把 30 条其实没召回证据的判成命中、还把分数算高。
                        # 判定函数直接复用 `metrics.quote_found`（Tier 1 的同一个口径），
                        # 两处各写一份的话，"这里命中、那里没命中"迟早出现。
                        quote_ranks = [
                            r for r in (
                                metrics.quote_found(results, e["quote"])
                                for e in (case.get("expect") or [])
                            ) if r
                        ]
                        first_quote_rank = min(quote_ranks) if quote_ranks else None
                        records.append({
                            "suite": s.name,
                            "arm": arm_name,
                            "case_id": case["id"],
                            "category": case.get("category"),
                            "label": label_of(case),
                            "question": case["question"],
                            "expected": sorted(expected),
                            # 命中期望证据的名次（1 起），None = 前 k 名内没命中
                            "first_quote_rank": first_quote_rank,
                            "search": {
                                "searched_kb_ids": out["searched_kb_ids"],
                                "n_results": len(results),
                                "candidate_k": out["candidate_k"],
                                "reranked": out["reranked"],
                                "rerank_skipped_reason": out["rerank_skipped_reason"],
                                "skipped_orphans": out["skipped_orphans"],
                                "dropped_non_current": out["dropped_non_current"],
                            },
                            "results": [
                                {
                                    "rank": rank,
                                    "document_name": r["document_name"],
                                    "score": r["score"],
                                    # 重排开过才有；留着是为了看"重排把谁提上来了"
                                    "vector_score": r.get("vector_score"),
                                    "retrieval_path": r.get("retrieval_path"),
                                    # 两份都留：quote 层是**结论口径**（与 Tier 1 同源），
                                    # 文档层只作排查线索（"是不是切块把证据切散了"）
                                    "has_expected_quote": first_quote_rank == rank,
                                    "is_expected_doc": Path(r["document_name"]).stem in expected,
                                }
                                for rank, r in enumerate(results, start=1)
                            ],
                        })
    return records


# ==================== 统计 ====================


def _percentile(sorted_vals: list[float], pct: float) -> float:
    """线性插值分位数（纯 Python，不引 numpy）。

    评测模块要能"clone 下来就能跑"，`Tier 1a` 的全部价值就在零外部依赖上。
    numpy 虽然装在 venv 里，但为一个分位数引进来会把那条性质悄悄丢掉。
    """
    if not sorted_vals:
        raise ValueError("空序列没有分位数")
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * pct / 100.0
    low = int(pos)
    high = min(low + 1, len(sorted_vals) - 1)
    frac = pos - low
    return sorted_vals[low] * (1 - frac) + sorted_vals[high] * frac


def describe(values: list[float]) -> dict | None:
    if not values:
        return None
    v = sorted(values)
    return {
        "n": len(v),
        "min": round(v[0], 4),
        "p10": round(_percentile(v, 10), 4),
        "p25": round(_percentile(v, 25), 4),
        "median": round(_percentile(v, 50), 4),
        "p75": round(_percentile(v, 75), 4),
        "max": round(v[-1], 4),
    }


def _sample_score(record: dict) -> tuple[float | None, str | None, float | None]:
    """从一条记录里取出"该关心哪个分数"，返回 `(score, 语义分层, 同一块的余弦)`。

    - 正样本：取**装著标注证据那一块**的分（`first_quote_rank`，与 Tier 1 同一口径）。
      一块都没装著返回 `(None, None, None)` —— 那是召回失败，**不能拿 0 分冒充**：
      0 分会被算进"正样本分数很低"，把阈值判得过于悲观。
    - 负样本：取 top-1 的分（关心的是"最强的最相关"）。
    - 陷阱：同上取 top-1，但只单列，不进任何阈值计算。

    第三个返回值只在重排臂里有值（`vector_score` 是重排前的余弦）：它让"阈值加在
    向量层还是重排层"这个问题不用再跑一遍就能对比 —— 同一次检索里两个数都在。
    """
    if record["label"] == LABEL_POS:
        rank = record.get("first_quote_rank")
        if not rank:
            return None, None, None
        item = record["results"][rank - 1]
        return item["score"], item["retrieval_path"], item.get("vector_score")
    if record["label"] in (LABEL_NEG, LABEL_TRAP):
        if not record["results"]:
            # 一条都没召回：分数为"没有"，不是 0。负样本真能召回 0 条是好消息，
            # 但把它写成 0 分会让"负样本分数很低"这件事看起来是分数判出来的。
            return None, None, None
        top = record["results"][0]
        return top["score"], top["retrieval_path"], top.get("vector_score")
    return None, None, None


def _sweep(pos: list[float], neg: list[float], thresholds: list[float]) -> list[dict]:
    """阈值扫描：给定 t，正样本保住几成、负样本拦住几成。

    这两个数必须**一起看**。只报"负样本拦住 90%"是没有意义的 ——
    把 t 设成 0.99 也能拦住 90%，代价是正样本几乎全丢。
    """
    if not pos or not neg:
        return []
    rows = []
    for t in thresholds:
        rows.append({
            "t": t,
            "pos_kept": round(sum(1 for s in pos if s >= t) / len(pos), 4),
            "neg_blocked": round(sum(1 for s in neg if s < t) / len(neg), 4),
        })
    return rows


def _collect(
    records: list[dict], which: int
) -> tuple[dict[str, list[float]], dict[str, dict[str, list[float]]]]:
    """按 `_sample_score` 的第 `which` 个返回值（0=score，2=重排前的分）分组。

    两个口径共用这一份分组逻辑而不是各写一遍：分开写的话，"score 那栏排除了未命中、
    余弦那栏忘了排除"这种不对称不会报错，只会让两张表的分母对不上而没人发现。
    """
    pooled: dict[str, list[float]] = {LABEL_POS: [], LABEL_NEG: [], LABEL_TRAP: []}
    by_path: dict[str, dict[str, list[float]]] = {}
    for rec in records:
        sampled = _sample_score(rec)
        value, path = sampled[which], sampled[1]
        if value is None:
            continue
        pooled[rec["label"]].append(value)
        if path:
            by_path.setdefault(path, {LABEL_POS: [], LABEL_NEG: [], LABEL_TRAP: []})
            by_path[path][rec["label"]].append(value)
    return pooled, by_path


def _block(pos: list[float], neg: list[float]) -> dict:
    d_pos, d_neg = describe(pos), describe(neg)
    gap = None
    enough = False
    separable = None
    if d_pos and d_neg:
        gap = round(d_pos["min"] - d_neg["max"], 4)
        # 两组都够数才给结论。理由是踩出来的：manufacturing 的 hybrid 臂里
        # `vector` 那一层恰好 1 条正样本、1 条负样本，gap=+0.008，机器会兴高采烈地
        # 报"✅ 可分"—— 那其实是一个样本跟另一个样本比大小，下一次改一个分块参数就翻。
        # n<3 时"最小值"就是那一条样本本身，没有任何统计含义。
        enough = d_pos["n"] >= MIN_VERDICT_N and d_neg["n"] >= MIN_VERDICT_N
        if enough:
            # 可分 = 最弱的真命中仍然高于最强的最相关"没有答案"。等号不算可分：
            # 相等时阈值 t 取那个值会同时命中两边，边界没有落脚的地方。
            separable = gap > 0
    return {
        "pos": d_pos,
        "neg": d_neg,
        "gap": gap,
        "enough_samples": enough,
        "separable": separable,
        # 建议阈值 = 正样本下界，即"刚好一条正样本都不丢"的那条线。
        # 负样本在这一行里被拦住多少，就是这条路能白拿的收益。
        "suggested_t": d_pos["min"] if d_pos else None,
        "neg_blocked_at_suggested": (
            round(sum(1 for s in neg if s < d_pos["min"]) / len(neg), 4)
            if d_pos and neg else None
        ),
        "sweep": _sweep(pos, neg, [0.05, 0.10, 0.20, 0.30, 0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70, 0.75]),
    }


def summarize(records: list[dict]) -> dict:
    """把一个套件（一个臂）的原始记录压成统计表。"""
    pooled, by_path = _collect(records, 0)
    pre_rerank, pre_by_path = _collect(records, 2)

    missed_positive = [
        r["case_id"] for r in records
        if r["label"] == LABEL_POS and not r.get("first_quote_rank")
    ]

    def _pack(p: dict[str, list[float]], b: dict[str, dict[str, list[float]]]) -> dict:
        return {
            "pooled": {
                "counts": {k: len(v) for k, v in p.items()},
                **_block(p[LABEL_POS], p[LABEL_NEG]),
            },
            "by_path": {
                path: {
                    "counts": {k: len(v) for k, v in groups.items()},
                    **_block(groups[LABEL_POS], groups[LABEL_NEG]),
                }
                for path, groups in sorted(b.items())
            },
            "trap": describe(p[LABEL_TRAP]),
        }

    out = _pack(pooled, by_path)
    # 重排臂里同一次检索还带着重排前的分，两个口径并排放才能回答
    # "阈值该加在向量层还是重排层"（加在前面能省掉重排的钱，加在后面精度更高）。
    if pooled[LABEL_POS] and pre_rerank[LABEL_POS]:
        out["pre_rerank"] = _pack(pre_rerank, pre_by_path)
    out["missed_positive"] = missed_positive
    return out


# ==================== 渲染 ====================


def _fmt(block: dict) -> str:
    def row(name: str, d: dict | None) -> str:
        if not d:
            return f"    {name:<6} —— 没有样本"
        return (f"    {name:<6} n={d['n']:<4} min={d['min']:.3f} p10={d['p10']:.3f} "
                f"中位={d['median']:.3f} p75={d['p75']:.3f} max={d['max']:.3f}")
    return row("正样本", block["pos"]) + "\n" + row("负样本", block["neg"])


def _render_pack(title: str, pack: dict, missed: list[str] | None = None) -> list[str]:
    """渲染一个"口径"（一次分数定义下的一整套统计）。"""
    lines: list[str] = [f"\n-- {title} --"]

    counts = pack["pooled"]["counts"]
    head = f"标签分布：正 {counts[LABEL_POS]} · 负 {counts[LABEL_NEG]} · 陷阱 {counts[LABEL_TRAP]}"
    if missed is not None:
        head += f"    正样本未命中 {len(missed)} 条" + (f"（{', '.join(missed)}）" if missed else "")
    lines.append(head)

    lines.append("\n  按 retrieval_path 分层（分数语义不同的几层，结论只看这里）：")
    rendered_any = False
    for path, block in pack["by_path"].items():
        rendered_any = True
        lines.append(f"\n    [{path}]")
        lines.append(_fmt(block))
        if not block["enough_samples"]:
            d_pos, d_neg = block["pos"], block["neg"]
            got = f"正 {d_pos['n'] if d_pos else '—'} / 负 {d_neg['n'] if d_neg else '—'}"
            hint = f"；差值 {block['gap']:+.3f} 只作线索" if block["gap"] is not None else ""
            lines.append(f"      可分性：样本不足（{got}，门槛各 {MIN_VERDICT_N}），不判定{hint}")
        elif block["separable"]:
            lines.append(
                f"      可分性：✅ 可分（gap={block['gap']:+.3f}）"
                f" → 阈值 ≈ {block['suggested_t']:.3f} 时正样本零损失、"
                f"负样本拦住 {block['neg_blocked_at_suggested']:.0%}"
            )
        else:
            lines.append(
                f"      可分性：❌ 重叠（gap={block['gap']:+.3f}）"
                f" —— 最弱真命中 {block['pos']['min']:.3f} 低于最强负样本 "
                f"{block['neg']['max']:.3f}，这一层没有可行的阈值"
            )
    if not rendered_any:
        lines.append("    （没有任何分层样本）")

    lines.append("\n  混合口径（多种语义混在一起，仅作对照、不作依据）：")
    lines.append(_fmt(pack["pooled"]))

    if pack["pooled"]["sweep"]:
        lines.append("\n  阈值扫描（混合口径）")
        lines.append("        t     正样本保住   负样本拦住")
        for r in pack["pooled"]["sweep"]:
            lines.append(f"      {r['t']:.2f}     {r['pos_kept']:>6.1%}      {r['neg_blocked']:>6.1%}")

    trap = pack["trap"]
    if trap:
        lines.append(
            f"\n  时效陷阱（must_refuse 但库里有，靠 _hydrate 挡，不算负样本）"
            f"\n      n={trap['n']} min={trap['min']:.3f} 中位={trap['median']:.3f} "
            f"max={trap['max']:.3f}"
        )
    return lines


def render(report: dict) -> str:
    lines: list[str] = []
    for suite_name, arms in report["suites"].items():
        for arm_name, summary in arms.items():
            lines.append(f"\n{'='*78}")
            lines.append(f"套件 {suite_name} / 臂 {arm_name}")
            lines.append("="*78)
            lines.extend(_render_pack("主口径：结果里真实的 score", summary, summary["missed_positive"]))
            if "pre_rerank" in summary:
                lines.extend(_render_pack(
                    "对照口径：重排前的分（同一条结果的 vector_score）\n"
                    "  注意这个字段名叫 vector_score，实际是重排前的 score —— 纯关键词命中的"
                    "那几条它是覆盖率而不是余弦。",
                    summary["pre_rerank"],
                ))
    return "\n".join(lines)


# ==================== 入口 ====================


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m evaluation.score_probe",
        description="量正负样本的检索分数分布，回答「阈值定不定得了」",
    )
    parser.add_argument(
        "--suite", action="append", choices=sorted(dataset.SUITES),
        help="要跑的套件，可重复；不给则跑全部",
    )
    parser.add_argument("--k", type=int, default=5, help="每条问句取几条（默认 5）")
    parser.add_argument(
        "--backend", choices=["sqlite", "mysql"], default="sqlite",
        help="sqlite（默认，零依赖）或 mysql（关键词路走生产全文检索）",
    )
    parser.add_argument(
        "--out", type=Path, default=None,
        help="原始记录落盘路径（默认 evaluation/results/score-probe-<日期>-<套件>.jsonl）",
    )
    parser.add_argument(
        "--reuse", type=Path, default=None,
        help="不重新检索，直接读一份已落盘的原始记录重出摘要 —— 改统计口径时用它，"
             "免得为了一行分组逻辑重调几百次 embedding",
    )
    args = parser.parse_args(argv)

    # 中文输出到 Windows 控制台会被 GBK 卡住。显式切 UTF-8，
    # 失败就静默放过（重定向到文件时本来就没有这个问题）。
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass

    if args.reuse:
        all_records = [
            json.loads(line)
            for line in args.reuse.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        if args.suite:
            all_records = [r for r in all_records if r["suite"] in args.suite]
        suite_names = sorted({r["suite"] for r in all_records})
        print(f"复用 {args.reuse}（{len(all_records)} 条记录），不重新检索", file=sys.stderr)
    else:
        if not settings.EMBEDDING_API_KEY:
            print("未配置 EMBEDDING_API_KEY —— 造不出向量，分数探针无法运行。", file=sys.stderr)
            return 2
        suite_names = args.suite or sorted(dataset.SUITES)
        backend = None if args.backend == "sqlite" else "mysql"
        all_records = []
        for name in suite_names:
            print(f"正在采集 {name} …", file=sys.stderr)
            all_records.extend(probe_suite(dataset.suite(name), args.k, backend))

    report: dict = {
        "date": date.today().isoformat(), "k": args.k,
        "backend": args.backend, "suites": {},
    }
    for name in suite_names:
        records = [r for r in all_records if r["suite"] == name]
        report["suites"][name] = {
            arm: summarize([r for r in records if r["arm"] == arm])
            for arm, _hybrid, _rerank in ARMS
        }

    if args.reuse:
        # 复用模式下**绝不重写原始记录**：那份文件是上一次真跑出来的证据，
        # 覆盖它等于把证据换成"这次重算的结论"，再想复核就没有原始数据了。
        print(render(report))
        summary_path = args.reuse.with_suffix(".summary.json")
        summary_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\n统计摘要：{summary_path}")
        print(f"原始记录（未改动）：{args.reuse}")
        return 0

    # 文件名带上跑了哪几套：只按日期命名的话，`--suite policy` 和 `--suite manufacturing`
    # 会前后脚覆盖同一个文件 —— 后跑的那次把前一次的原始记录抹掉，而摘要还在，
    # 于是"摘要里有、原始记录里查不到"，无法复核。踩过一次，改掉。
    slug = "all" if len(suite_names) > 1 else suite_names[0]
    out_path = args.out or (
        Path(__file__).resolve().parent / "results" / f"score-probe-{report['date']}-{slug}.jsonl"
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as fp:
        for rec in all_records:
            fp.write(json.dumps(rec, ensure_ascii=False) + "\n")

    summary_path = out_path.with_suffix(".summary.json")
    summary_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(render(report))
    print(f"\n原始记录：{out_path}")
    print(f"统计摘要：{summary_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
