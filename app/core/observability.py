"""全链路可观测性：X-Request-ID 上下文中间件 + Prometheus 指标注册表。

设计取舍：
  - `request_id_var` 使用标准库 `contextvars.ContextVar`，天然隔离异步请求与线程池；
  - `MetricsRegistry` 采用轻量线程安全内存计数器（零重型外部依赖），直接输出标准
    Prometheus 0.0.4 文本格式，可供 Prometheus / VictoriaMetrics / Grafana 直接抓取。
"""

from collections import defaultdict
from contextvars import ContextVar
import re
import threading
import time
import uuid

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")

_SAFE_REQ_ID_RE = re.compile(r"^[A-Za-z0-9._\-]{1,64}$")
_NUM_SEG_RE = re.compile(r"/\d+(?=/|$)")


def get_request_id() -> str:
    return request_id_var.get()


def _normalize_path_label(path: str) -> str:
    """将 URL 路径中的纯数字 ID 折叠为 `:id`，防止高基数打爆指标维度。"""
    return _NUM_SEG_RE.sub("/:id", path or "/")


class MetricsRegistry:
    """线程安全的轻量 Prometheus 指标注册表。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.http_requests: dict[tuple[str, str, int], int] = defaultdict(int)
        self.http_duration_ms_sum: float = 0.0
        self.http_duration_ms_count: int = 0

        self.qa_requests: dict[tuple[str, str, str], int] = defaultdict(int)
        self.qa_tokens: dict[str, int] = defaultdict(int)
        self.qa_rerank_degraded: int = 0
        self.qa_latency_ms_sum: float = 0.0
        self.qa_latency_ms_count: int = 0
        self.qa_ttft_ms_sum: float = 0.0
        self.qa_ttft_ms_count: int = 0

    def observe_http(self, method: str, path: str, status: int, elapsed_ms: float) -> None:
        label_path = _normalize_path_label(path)
        with self._lock:
            self.http_requests[(method.upper(), label_path, int(status))] += 1
            self.http_duration_ms_sum += max(0.0, elapsed_ms)
            self.http_duration_ms_count += 1

    def observe_qa(
        self,
        *,
        mode: str,
        hit: bool,
        channel: str = "web",
        input_tokens: int = 0,
        output_tokens: int = 0,
        rerank_degraded: bool = False,
        elapsed_ms: int = 0,
        ttft_ms: int | None = None,
    ) -> None:
        hit_label = "true" if hit else "false"
        with self._lock:
            self.qa_requests[(mode, hit_label, channel)] += 1
            self.qa_tokens["input"] += max(0, int(input_tokens or 0))
            self.qa_tokens["output"] += max(0, int(output_tokens or 0))
            if rerank_degraded:
                self.qa_rerank_degraded += 1
            self.qa_latency_ms_sum += max(0.0, float(elapsed_ms or 0))
            self.qa_latency_ms_count += 1
            if ttft_ms is not None:
                self.qa_ttft_ms_sum += max(0.0, float(ttft_ms))
                self.qa_ttft_ms_count += 1

    def render_prometheus(self, *, job_counts: dict[str, int] | None = None) -> str:
        lines: list[str] = []
        with self._lock:
            lines.append("# HELP ekb_http_requests_total Total HTTP requests handled")
            lines.append("# TYPE ekb_http_requests_total counter")
            for (method, path, status), val in sorted(self.http_requests.items()):
                esc_path = path.replace("\\", "\\\\").replace('"', '\\"')
                lines.append(
                    f'ekb_http_requests_total{{method="{method}",path="{esc_path}",status="{status}"}} {val}'
                )

            lines.append("# HELP ekb_http_request_duration_ms_sum Total HTTP latency in milliseconds")
            lines.append("# TYPE ekb_http_request_duration_ms_sum counter")
            lines.append(f"ekb_http_request_duration_ms_sum {self.http_duration_ms_sum:.2f}")
            lines.append("# HELP ekb_http_request_duration_ms_count Count of observed HTTP requests")
            lines.append("# TYPE ekb_http_request_duration_ms_count counter")
            lines.append(f"ekb_http_request_duration_ms_count {self.http_duration_ms_count}")

            lines.append("# HELP ekb_qa_requests_total Total QA requests by mode, hit and channel")
            lines.append("# TYPE ekb_qa_requests_total counter")
            for (mode, hit_label, channel), val in sorted(self.qa_requests.items()):
                lines.append(
                    f'ekb_qa_requests_total{{mode="{mode}",hit="{hit_label}",channel="{channel}"}} {val}'
                )

            lines.append("# HELP ekb_qa_tokens_total Total LLM tokens consumed")
            lines.append("# TYPE ekb_qa_tokens_total counter")
            for kind in ("input", "output"):
                lines.append(f'ekb_qa_tokens_total{{type="{kind}"}} {self.qa_tokens.get(kind, 0)}')

            lines.append("# HELP ekb_qa_rerank_degraded_total Total rerank degradations")
            lines.append("# TYPE ekb_qa_rerank_degraded_total counter")
            lines.append(f"ekb_qa_rerank_degraded_total {self.qa_rerank_degraded}")

            lines.append("# HELP ekb_qa_latency_ms_sum Sum of QA end-to-end latency in milliseconds")
            lines.append("# TYPE ekb_qa_latency_ms_sum counter")
            lines.append(f"ekb_qa_latency_ms_sum {self.qa_latency_ms_sum:.2f}")
            lines.append("# HELP ekb_qa_latency_ms_count Count of QA requests")
            lines.append("# TYPE ekb_qa_latency_ms_count counter")
            lines.append(f"ekb_qa_latency_ms_count {self.qa_latency_ms_count}")

            lines.append("# HELP ekb_qa_ttft_ms_sum Sum of streaming TTFT in milliseconds")
            lines.append("# TYPE ekb_qa_ttft_ms_sum counter")
            lines.append(f"ekb_qa_ttft_ms_sum {self.qa_ttft_ms_sum:.2f}")
            lines.append("# HELP ekb_qa_ttft_ms_count Count of streaming TTFT observations")
            lines.append("# TYPE ekb_qa_ttft_ms_count counter")
            lines.append(f"ekb_qa_ttft_ms_count {self.qa_ttft_ms_count}")

        if job_counts is not None:
            lines.append("# HELP ekb_ingestion_jobs_current Current ingestion jobs by status")
            lines.append("# TYPE ekb_ingestion_jobs_current gauge")
            for status, cnt in sorted(job_counts.items()):
                lines.append(f'ekb_ingestion_jobs_current{{status="{status}"}} {cnt}')

        return "\n".join(lines) + "\n"


metrics_registry = MetricsRegistry()


class RequestIdMiddleware(BaseHTTPMiddleware):
    """生成或透传 X-Request-ID，写入日志上下文，并采集 HTTP 请求耗时指标。"""

    async def dispatch(self, request: Request, call_next) -> Response:
        incoming = (request.headers.get("X-Request-ID") or "").strip()
        req_id = incoming if _SAFE_REQ_ID_RE.match(incoming) else uuid.uuid4().hex[:16]
        token = request_id_var.set(req_id)
        started = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Request-ID"] = req_id
            return response
        finally:
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            metrics_registry.observe_http(
                request.method, request.url.path, status_code, elapsed_ms
            )
            request_id_var.reset(token)
