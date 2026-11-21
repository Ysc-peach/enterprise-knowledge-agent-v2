"""重排（Rerank）—— BAAI/bge-reranker-v2-m3 @ 硅基流动。

职责：把向量检索多召回出来的候选（默认 20 条）按「与问题的真实相关性」重新排序，
取前 N 条交给大模型。分工是：**向量检索保召回率，重排保精度**。

为什么用原生 httpx，而不像 embedding 那样用 LangChain：
  **OpenAI 兼容协议没有 rerank 端点**（OpenAI 压根没这个 API），所以 langchain-openai
  完全用不上；走 LangChain 就得再装 langchain-community 并自己找/写硅基流动的集成 ——
  为一次 HTTP 调用背一个大包不划算。httpx 从 Phase 5 起就是项目依赖，这条路**零新依赖**。

实测（2026-10-04）：
  · `POST {base}/rerank`，body = {model, query, documents[], top_n}
  · 返回 `{id, meta, results: [{index, relevance_score, document}]}`
  · **分数区分度远好于向量相似度**：相关 0.698 / 无关 0.0002（向量是 0.75 / 0.52）——
    它能把"勉强被召回、其实毫不相关"的噪声压到接近于 0
  · 批量 100 条约 1.7 秒，延迟不随条数线性增长
  · 错误是 **HTTP 400 + body 里的 code**（20012 模型不存在 / 20015 参数非法），
    与我们「HTTP 恒 200、真实码在 body」的约定相反 → 必须显式判 status_code
"""

import ipaddress
import logging
import math
import os

import httpx

from app.config import settings
from app.core.exceptions import AppException
from app.core.response import ErrorCode

logger = logging.getLogger(__name__)


def _unbracket_ipv6_no_proxy(value: str) -> str:
    """把 `NO_PROXY` 里**整项就是带方括号 IPv6** 的条目去掉方括号，其余原样。

    为什么去括号是等价的、而不是"改配置"：httpx 的 `get_environment_proxies()`
    对 IPv6 期望的就是不带括号的形式（它自己再补回 `all://[<addr>]` 挂载）。
    带括号时 `is_ipv6_hostname("[::1]")` 为假，落到通配分支拼出 `all://*[::1]`，
    URL 解析器把 `::1]` 当端口 → `InvalidURL: Invalid port: ':1]'`。
    所以 `[::1]` 与 `::1` 指的是同一个 bypass 主机，只有后者 httpx 认。

    ⚠️ 只动"整项"：`[::1]:8080` 去括号会变成 `::1:8080` —— 那是**另一个合法 IPv6**，
    等于静默改掉别人的网络路径。httpx 的 no_proxy 解析本来就不支持端口，这种项留着不动。
    """
    items = []
    for item in value.split(","):
        stripped = item.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            try:
                ipaddress.IPv6Address(stripped[1:-1])
            except ValueError:
                items.append(item)      # 不是 IPv6（例如 `[localhost]`），不许碰
                continue
            items.append(item.replace("[", "", 1).replace("]", "", 1))
        else:
            items.append(item)
    return ",".join(items)


def _normalize_proxy_env() -> None:
    """进程启动时把 `NO_PROXY` 规范化一次；没什么可修就一个字节都不写。

    为什么在**导入时**做：故障发生在 `httpx.Client()` 构造期间（env → 代理挂载表），
    在任何网络 I/O 之前，而 `httpx.post` 每次调用都新建 Client —— 等到调用时再修
    就得多一条"记得先调"的约定。env 是进程启动时继承的，导入时改一次就够。

    为什么改 env 而不是 `trust_env=False`：后者会把 HTTP(S)_PROXY 一起丢掉，
    需要走代理才能出网的环境（公司内网）直接连不上上游 —— 那是拿一个故障换另一个。
    本模块是仓库里唯一用原生 httpx 的地方（embedding/llm 走 openai SDK 的 httpx2，
    已在 requirements.txt 里钉到修好解析的版本），所以规范化只挂在这里。
    """
    for var in ("NO_PROXY", "no_proxy"):
        raw = os.environ.get(var)
        if raw is None:
            continue
        fixed = _unbracket_ipv6_no_proxy(raw)
        if fixed != raw:
            os.environ[var] = fixed
            # 只报变量名：NO_PROXY 的值是内网主机清单，进日志等于换个地方泄露拓扑
            logger.warning(
                "%s 里带方括号的 IPv6 已去括号（httpx 只认不带括号的形式，"
                "否则重排客户端建不起来）", var,
            )


_normalize_proxy_env()


def _endpoint() -> str:
    """重排地址。

    base URL 为空必须**在这里**就判掉，不能让它拼出相对路径：`"" + "/rerank"`
    得到的是 `"/rerank"`，而 httpx 取 cookie 时会把该 URL 交给 `urllib.request`，
    urllib 只认带 scheme 的绝对 URL，于是抛 `ValueError: unknown url type: '/rerank'`
    —— 报错点落在另一个库里，看不出真正原因是没配地址（2026-11-21 首次 CI 的现场）。

    口径与 embedding.py 的 `_get_client()` 对称：那两行检查是同一个缺口的两半，
    这里少了一半，就成了「embedding 报得出配置缺失、rerank 报不出」。
    """
    base = settings.EMBEDDING_BASE_URL.strip()
    if not base:
        raise AppException(ErrorCode.EMBEDDING_ERROR, "未配置 EMBEDDING_BASE_URL")
    return base.rstrip("/") + "/rerank"


def _wrap_error(exc: Exception) -> AppException:
    """把上游异常收敛成我们自己的错误码。

    复用 50007（EMBEDDING_ERROR）而不是新增一个码：rerank 和 embedding 是
    **同一家服务商、同一个 key**（硅基流动），分开两个码反而让排障更绕
    —— 看到 50007 就知道该去查硅基流动那套配置。

    上游原文只进日志、不进响应（可能带 base_url、模型名等内部信息），
    响应统一给一句话，口径与 embedding.py / llm.py 一致。
    """
    logger.warning("Rerank 调用失败: %s", str(exc)[:300])
    return AppException(ErrorCode.EMBEDDING_ERROR, "重排服务调用失败，请稍后重试")


def rerank(query: str, documents: list[str], top_n: int) -> list[tuple[int, float]]:
    """对候选文档重排，返回 `[(候选原始下标, 相关性分数)]`，按分数降序。

    返回值用**原始下标**而不是文档本身，是为了让调用方能把分数写回它自己的数据结构
    （那些结构里还带着 chunk_id / document_id / 页码，重排不该把它们丢掉）。
    """
    if not documents:
        return []

    if not settings.EMBEDDING_API_KEY:
        raise AppException(ErrorCode.EMBEDDING_ERROR, "未配置 EMBEDDING_API_KEY")

    # 地址必须在 try **之外**算：下面那个 `except Exception` 会把任何异常收敛成
    # 「重排服务调用失败」，配置缺失一旦在里面抛，就伪装成上游故障 ——
    # 用户和日志都看不出是没配地址。放在这里与上面那条 key 检查同一个层级。
    endpoint = _endpoint()

    payload = {
        "model": settings.RERANK_MODEL,
        "query": query,
        "documents": documents,
        "top_n": max(1, min(top_n, len(documents))),
        "return_documents": False,
    }
    try:
        resp = httpx.post(
            endpoint,
            headers={
                "Authorization": "Bearer " + settings.EMBEDDING_API_KEY,
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=settings.RERANK_TIMEOUT,
        )
    except Exception as exc:  # noqa: BLE001 — 网络层异常类型不稳定，统一包装
        raise _wrap_error(exc) from exc

    # 显式判状态码：上游是 HTTP 400 + body 里的 code，与我们"HTTP 恒 200"的约定相反
    if resp.status_code != 200:
        raise _wrap_error(RuntimeError("HTTP %s %s" % (resp.status_code, resp.text[:200])))

    try:
        data = resp.json()
        items = data.get("results") or []
    except Exception as exc:  # noqa: BLE001
        raise _wrap_error(exc) from exc

    pairs: list[tuple[int, float]] = []
    for item in items:
        index = item.get("index")
        score = item.get("relevance_score")
        if index is None or score is None:
            logger.warning("Rerank 返回项缺字段，已跳过: %s", str(item)[:120])
            continue
        # 解析必须在降级承诺之内：int/float 抛的 ValueError 不是 AppException，
        # 漏出去会穿透 vector_service 的降级层把整个问答打成 500。
        # 口径与缺字段/越界一致：脏项跳过，全脏返空由 search 降级接住。
        try:
            idx = int(index)
            value = float(score)
        except (TypeError, ValueError):
            logger.warning("Rerank 返回项数值非法，已跳过: %s", str(item)[:120])
            continue
        if isinstance(index, float) and not index.is_integer():
            # 1.5 会被 int() 静默截成 1，分数按到别的文档上 —— 和越界同罪
            logger.warning("Rerank 返回下标非整数，已跳过: index=%s", index)
            continue
        if not (0 <= idx < len(documents)):
            # 越界说明上游返回和我们的输入对不上，硬用会错位到别的文档上
            logger.warning("Rerank 返回下标越界，已跳过: index=%s 候选数=%s", index, len(documents))
            continue
        if not math.isfinite(value):
            # NaN/inf 解析得动，但进 SSE meta 就是非法 JSON
            logger.warning("Rerank 返回分数非有限值，已跳过: index=%s score=%s", index, score)
            continue
        pairs.append((idx, value))

    logger.info("Rerank 完成 candidates=%s 返回=%s model=%s", len(documents), len(pairs), settings.RERANK_MODEL)
    return pairs
