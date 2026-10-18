"""配置预检：确认 .env 里那四个外部依赖真的能用。

为什么要有这个脚本（2026-10-18 实测逼出来的）：填 key 那次同时错了三处，
而每一处都会让评测"全红"，红的原因却完全不同 ——
占位符没改（MILVUS_HOST 还是 your_milvus_host）、base_url 多抄了一段路径
（`.../v1/embeddings` 而不是 `.../v1`，于是嵌入与重排双双 404）、
容器被 Docker Desktop 关掉过。三个都长得像"key 不对"。
先花三次调用把它们分开，比跑完 36 次再回头查便宜得多。

只打印**非密钥**信息（模型名、维度、条数、耗时、错误摘要）；密钥只看长度，不看内容。
任何一步失败都继续跑完剩下的，这样一轮就能看全部问题，不用改一行跑一次。

    .venv\\Scripts\\python.exe scripts\\preflight.py
"""
import os
import sys
import time

sys.path.insert(0, os.getcwd())  # 直接 `python scripts\preflight.py` 时把仓库根挂上 path（同 benchmark.py）

results = []


def step(name, fn):
    t0 = time.monotonic()
    try:
        detail = fn()
        results.append(("PASS", name, f"{int((time.monotonic()-t0)*1000)}ms  {detail}"))
    except Exception as exc:
        msg = " ".join(str(exc).split())[:220]
        results.append(("FAIL", name, f"{type(exc).__name__}: {msg}"))


def check_config():
    from app.config import settings
    missing = []
    for f in ("LLM_API_KEY", "EMBEDDING_API_KEY"):
        v = getattr(settings, f, "") or ""
        missing.append(f"{f}={'已设(' + str(len(v)) + '字符)' if v else '空'}")
    info = " ".join(missing) + (
        f" | llm={settings.LLM_MODEL}@{settings.LLM_BASE_URL}"
        f" emb={settings.EMBEDDING_MODEL}@{settings.EMBEDDING_BASE_URL}"
        f" rerank={settings.RERANK_MODEL} enabled={settings.RAG_RERANK_ENABLED}"
        f" milvus={settings.MILVUS_HOST}:{settings.MILVUS_PORT}"
    )
    if not (settings.LLM_API_KEY and settings.EMBEDDING_API_KEY):
        raise RuntimeError("有 key 还是空的，后面几步必然连不上：" + info)
    return info


def check_milvus():
    from app.rag import vector_store
    h = vector_store.health()
    return (f"server={h.get('server_version')} collection_exists={h.get('collection_exists')} "
            f"向量条数={vector_store.count()}")


def check_embedding():
    from app.config import settings
    from app.rag import embedding
    vec = embedding.embed_query("差旅住宿标准是多少")
    if not isinstance(vec, list) or not vec:
        raise RuntimeError(f"返回的不是非空列表：{type(vec)}")
    if len(vec) != settings.EMBEDDING_DIM:
        raise RuntimeError(f"维度不对：返回 {len(vec)}，配置 EMBEDDING_DIM={settings.EMBEDDING_DIM}")
    return f"dim={len(vec)} 首值={vec[0]:.4f}"


def check_llm():
    from app.rag import llm, prompt
    out = llm.chat(prompt.SYSTEM_PROMPT, "参考资料：\n[1] 来源：a.txt\n住宿 800 元/晚\n\n问题：住宿多少钱",
                   max_tokens=64)
    text = (out.get("answer") or "").strip()
    if not text:
        raise RuntimeError("模型返回空内容")
    return f"finish={out.get('finish_reason')} 答={text[:40]!r}"


def check_rerank():
    from app.config import settings
    if not settings.RAG_RERANK_ENABLED:
        return "跳过（RAG_RERANK_ENABLED=false）"
    from app.rag import reranker
    pairs = reranker.rerank("住宿多少钱", ["住宿标准：经理级 800 元/晚", "年假 5 天"], top_n=2)
    if not pairs:
        raise RuntimeError("重排返回空")
    return f"返回 {len(pairs)} 条，首位分数={pairs[0][1]:.4f}"


step("配置读取（.env 有没有被加载）", check_config)
step("Milvus 可达", check_milvus)
step("Embedding（bge-m3）", check_embedding)
step("对话模型（LLM 模型名与端点）", check_llm)
step("重排（bge-reranker）", check_rerank)

print("=" * 72)
bad = 0
for state, name, detail in results:
    if state == "FAIL":
        bad += 1
    print(f"[{state}] {name}\n       {detail}")
print("=" * 72)
print("预检结果：", "全部通过，可以跑评测" if bad == 0 else f"{bad} 项失败，先修配置再跑")
