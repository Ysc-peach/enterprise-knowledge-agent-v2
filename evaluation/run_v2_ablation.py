"""V2.1 / V2.2 真实量化消融评测脚本（不污染本地 MySQL / Milvus）。

运行三组真实消融对照：
  1. 切分与父子分层索引消融（真实 BGE-M3 Embedding）：
     在 `policy`（34 文档 / 108 用例）与 `manufacturing`（25 文档 / 108 用例）上对比：
       - Baseline: `FixedChunker(600/100)`
       - V2.1 Child: `StructureParentChildChunker(350/60)`
       - V2.1 Parent-Child + Contextual Embedding: 章节路径注入向量 + 父块回拼
     输出 Doc Hit@1 / Hit@5 / MRR@5、Quote Hit@5 与表格条款 Quote Hit@5。
  2. 多轮指代改写消融（真实 LLM，`evaluation/datasets/multiturn.json` 40 条）：
     对比 `RAG_QUERY_REWRITE_ENABLED=false`（原问直查）vs `true`（`rewrite_query`）在
     `anaphora_ellipsis` / `condition_refinement` / `topic_switch` 三类上的准确率与平均延迟。
  3. 流式首字延迟（TTFT）实测：对比流式首字到达耗时 vs 整段生成完成耗时。

结果写入 `evaluation/results/v2_ablation_report.json` 并打印 Markdown 汇总表。
"""

from datetime import datetime
import json
import math
from pathlib import Path
import sys
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import settings
from app.rag import cleaner, embedding, llm, loader
from app.rag.chunkers import FixedChunker, StructureParentChildChunker
from app.rag.rewriter import rewrite_query


def _cosine_top_k(q_vec: list[float], doc_vecs: list[list[float]], k: int) -> list[int]:
    q_norm = math.sqrt(sum(x * x for x in q_vec)) or 1e-12
    scores: list[tuple[float, int]] = []
    for idx, dv in enumerate(doc_vecs):
        dot = sum(a * b for a, b in zip(q_vec, dv))
        d_norm = math.sqrt(sum(x * x for x in dv)) or 1e-12
        scores.append((dot / (q_norm * d_norm), idx))
    scores.sort(key=lambda t: t[0], reverse=True)
    return [idx for _, idx in scores[:k]]


def _embed_batched(texts: list[str], batch_size: int = 32) -> list[list[float]]:
    out: list[list[float]] = []
    for i in range(0, len(texts), batch_size):
        out.extend(embedding.embed_texts(texts[i : i + batch_size]))
    return out


def _load_cases(jsonl_path: Path) -> list[dict[str, Any]]:
    cases = []
    for line in jsonl_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        obj = json.loads(line)
        if obj.get("expect"):  # 仅取有预期文档与原文依据的可答用例
            cases.append(obj)
    return cases


def _eval_corpus_ablation(name: str, corpus_dir: Path, cases_path: Path) -> dict[str, Any]:
    files = sorted(
        p for p in corpus_dir.rglob("*") if p.is_file() and p.suffix.lower() in {".md", ".txt"}
    )
    cases = _load_cases(cases_path)
    q_texts = [c["question"] for c in cases]
    q_vecs = _embed_batched(q_texts, batch_size=32)

    fixed_chunker = FixedChunker()
    struct_chunker = StructureParentChildChunker()

    # 构建三组索引语料
    fixed_items: list[dict[str, Any]] = []
    struct_raw_items: list[dict[str, Any]] = []
    struct_ctx_items: list[dict[str, Any]] = []

    for f in files:
        doc_stem = f.stem
        loaded = loader.load(f, f.suffix.lstrip("."))
        pages = cleaner.clean_pages(loaded.pages)

        fr = fixed_chunker.chunk(pages, chunk_size=600, chunk_overlap=100)
        for c in fr.children:
            fixed_items.append({"doc": doc_stem, "embed": c.content, "gen": c.content, "path": None})

        sr = struct_chunker.chunk(pages, chunk_size=350, chunk_overlap=60, parent_chunk_size=1500)
        parent_map = {p.parent_index: p.content for p in sr.parents}
        for c in sr.children:
            p_content = parent_map.get(c.parent_index, c.content) if c.parent_index is not None else c.content
            embed_ctx = f"[章节: {c.section_path}]\n{c.content}" if c.section_path else c.content
            struct_raw_items.append({"doc": doc_stem, "embed": c.content, "gen": c.content, "path": c.section_path})
            struct_ctx_items.append({"doc": doc_stem, "embed": embed_ctx, "gen": p_content, "path": c.section_path})

    configs = [
        ("Fixed(600/100)", fixed_items),
        ("Structure-Child(350/60)", struct_raw_items),
        ("Structure+Ctx+Parent", struct_ctx_items),
    ]

    results: dict[str, Any] = {
        "corpus": name,
        "docs": len(files),
        "answerable_cases": len(cases),
        "variants": {},
    }

    for label, items in configs:
        vecs = _embed_batched([it["embed"] for it in items], batch_size=32)
        doc_hit1 = doc_hit5 = quote_hit5 = table_total = table_quote_hit5 = 0
        mrr_sum = 0.0

        for case, qv in zip(cases, q_vecs):
            top5_idx = _cosine_top_k(qv, vecs, 5)
            top5 = [items[i] for i in top5_idx]
            expect = case["expect"]
            expect_docs = {e["doc"] for e in expect}
            expect_quotes = [e["quote"] for e in expect if e.get("quote")]
            is_table_case = any("|" in q for q in expect_quotes)
            if is_table_case:
                table_total += 1

            # Doc Hit@1 / Hit@5 / MRR@5
            if top5 and top5[0]["doc"] in expect_docs:
                doc_hit1 += 1
            rank = next((r + 1 for r, it in enumerate(top5) if it["doc"] in expect_docs), None)
            if rank is not None:
                doc_hit5 += 1
                mrr_sum += 1.0 / rank

            # Quote Hit@5（检查送给生成的文本 gen 中是否完整包含期望条款原文）
            joined_gen = "\n".join(it["gen"] for it in top5)
            q_matched = any(q in joined_gen for q in expect_quotes)
            if q_matched:
                quote_hit5 += 1
                if is_table_case:
                    table_quote_hit5 += 1

        n = len(cases) or 1
        path_cov = sum(1 for it in items if it["path"]) / (len(items) or 1)
        results["variants"][label] = {
            "chunks": len(items),
            "section_path_cov": round(path_cov, 4),
            "doc_hit_at_1": round(doc_hit1 / n, 4),
            "doc_hit_at_5": round(doc_hit5 / n, 4),
            "doc_mrr_at_5": round(mrr_sum / n, 4),
            "quote_hit_at_5": round(quote_hit5 / n, 4),
            "table_cases": table_total,
            "table_quote_hit_at_5": round(table_quote_hit5 / table_total, 4) if table_total else None,
        }
    return results


def _check_multiturn_query(text: str, must_any: list[str], must_not: list[str]) -> bool:
    t = (text or "").lower()
    ok_any = True if not must_any else any(w.lower() in t for w in must_any)
    ok_not = all(w.lower() not in t for w in must_not)
    return ok_any and ok_not


def _eval_multiturn() -> dict[str, Any]:
    raw = json.loads((ROOT / "evaluation" / "datasets" / "multiturn.json").read_text(encoding="utf-8"))
    samples = raw["samples"]
    settings.RAG_QUERY_REWRITE_ENABLED = True

    cats = ("anaphora_ellipsis", "condition_refinement", "topic_switch")
    base_pass = {c: 0 for c in cats}
    rw_pass = {c: 0 for c in cats}
    cat_total = {c: 0 for c in cats}
    latencies: list[int] = []
    rewritten_cnt = 0

    for s in samples:
        cat = s["category"]
        cat_total[cat] += 1
        history = [(r, txt) for r, txt in s["history"]]
        q = s["query"]
        must_any = s.get("must_include_any") or []
        must_not = s.get("must_not_include") or []

        if _check_multiturn_query(q, must_any, must_not):
            base_pass[cat] += 1

        t0 = time.perf_counter()
        out_q, did_rw, _usage = rewrite_query(q, history)
        latencies.append(int((time.perf_counter() - t0) * 1000))
        if did_rw:
            rewritten_cnt += 1
        if _check_multiturn_query(out_q, must_any, must_not):
            rw_pass[cat] += 1

    tot = len(samples) or 1
    return {
        "total": len(samples),
        "rewritten_count": rewritten_cnt,
        "avg_latency_ms": int(sum(latencies) / len(latencies)) if latencies else 0,
        "baseline_pass_rate": round(sum(base_pass.values()) / tot, 4),
        "rewrite_pass_rate": round(sum(rw_pass.values()) / tot, 4),
        "by_category": {
            c: {
                "total": cat_total[c],
                "baseline_pass_rate": round(base_pass[c] / (cat_total[c] or 1), 4),
                "rewrite_pass_rate": round(rw_pass[c] / (cat_total[c] or 1), 4),
            }
            for c in cats
        },
    }


def _measure_streaming_ttft() -> dict[str, Any]:
    prompts = [
        "请用 3 条要点总结企业员工年假与病假申请的核心注意事项。",
        "请用表格对比一线城市与新一线城市差旅住宿标准及餐补说明。",
    ]
    ttfts: list[int] = []
    totals: list[int] = []
    for p in prompts:
        t0 = time.perf_counter()
        ttft = None
        for chunk in llm.stream_chat(
            "你是企业知识库助手，回答简明清晰。",
            p,
        ):
            if chunk.get("type") == "delta" and ttft is None:
                ttft = int((time.perf_counter() - t0) * 1000)
        total = int((time.perf_counter() - t0) * 1000)
        if ttft is not None:
            ttfts.append(ttft)
        totals.append(total)

    avg_ttft = int(sum(ttfts) / len(ttfts)) if ttfts else 0
    avg_total = int(sum(totals) / len(totals)) if totals else 0
    reduction = round((1 - avg_ttft / avg_total) * 100, 1) if avg_total else 0.0
    return {
        "model": settings.LLM_MODEL,
        "samples": len(prompts),
        "avg_ttft_ms": avg_ttft,
        "avg_total_ms": avg_total,
        "perceived_wait_reduction_pct": reduction,
    }


def main():
    print("1/3 Running policy corpus chunking ablation (real BGE-M3 embeddings)...")
    policy_res = _eval_corpus_ablation(
        "policy", ROOT / "evaluation" / "corpus", ROOT / "evaluation" / "cases.jsonl"
    )
    print("2/3 Running manufacturing corpus chunking ablation (real BGE-M3 embeddings)...")
    mfg_res = _eval_corpus_ablation(
        "manufacturing", ROOT / "evaluation" / "corpus_mfg", ROOT / "evaluation" / "cases_mfg.jsonl"
    )
    print("3/3 Running 40-case multi-turn query rewrite & streaming TTFT benchmarks (real LLM)...")
    mt_res = _eval_multiturn()
    ttft_res = _measure_streaming_ttft()

    report = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "embedding_model": settings.EMBEDDING_MODEL,
        "llm_model": settings.LLM_MODEL,
        "chunking_ablation": [policy_res, mfg_res],
        "multiturn_rewrite": mt_res,
        "streaming_ttft": ttft_res,
    }
    out_path = ROOT / "evaluation" / "results" / "v2_ablation_report.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"Saved report -> {out_path}")


if __name__ == "__main__":
    main()
