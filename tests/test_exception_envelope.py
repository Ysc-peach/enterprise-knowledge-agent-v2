"""标准 RESTful HTTP 状态码 + 统一信封 {code, message, data} 的守卫。

V2.0 起四类异常处理器统一返回真实 HTTP 状态码（400/401/403/404/409/422/429/500/502/503），
同时保持响应体为标准 `{code, message, data}` 结构，兼顾网关/监控标准语义与前端业务细分码。
"""

from starlette.testclient import TestClient

from app.core.exceptions import AppException
from app.core.response import ErrorCode


def _raw(client) -> TestClient:
    """raise_server_exceptions=False：看到 handler 真正返回的响应，
    而不是 TestClient 把未捕获异常重新抛出来。"""
    return TestClient(client.app, raise_server_exceptions=False)


def _assert_envelope(resp, status_code: int, code: int) -> None:
    assert resp.status_code == status_code, f"期望 HTTP {status_code}，实际 {resp.status_code}: {resp.text}"
    body = resp.json()
    assert set(body) == {"code", "message", "data"}, body
    assert body["code"] == code, body
    assert isinstance(body["message"], str) and body["message"], body


def test_app_exception_handler_returns_restful_status(client):
    """业务异常处理器（AppException）：按 ErrorCode 映射真实 HTTP 状态码。"""

    @client.app.get("/_probe_app_exception")
    def _probe():
        raise AppException(ErrorCode.FORBIDDEN, "没权限")

    _assert_envelope(_raw(client).get("/_probe_app_exception"), 403, ErrorCode.FORBIDDEN)


def test_app_exception_dependency_errors_return_5xx(client):
    """上游与存储依赖错误返回标准 502 / 503。"""

    @client.app.get("/_probe_milvus_down")
    def _probe_milvus():
        raise AppException(ErrorCode.MILVUS_ERROR, "向量库不可用")

    @client.app.get("/_probe_llm_down")
    def _probe_llm():
        raise AppException(ErrorCode.LLM_ERROR, "大模型失败")

    _assert_envelope(_raw(client).get("/_probe_milvus_down"), 503, ErrorCode.MILVUS_ERROR)
    _assert_envelope(_raw(client).get("/_probe_llm_down"), 502, ErrorCode.LLM_ERROR)


def test_validation_handler_returns_422(client):
    """参数校验处理器（RequestValidationError）：HTTP 422 + 业务码 40000。"""

    @client.app.get("/_probe_validation/{num}")
    def _probe(num: int):
        return {"num": num}

    _assert_envelope(
        _raw(client).get("/_probe_validation/not-an-int"), 422, ErrorCode.PARAM_ERROR
    )


def test_http_exception_handler_preserves_http_status(client):
    """HTTP 异常处理器（StarletteHTTPException，例：404）。"""
    _assert_envelope(
        _raw(client).get("/_definitely_not_a_route_9f3a"), 404, ErrorCode.NOT_FOUND
    )


def test_unhandled_exception_handler_returns_500(client):
    """兜底处理器（Exception）：HTTP 500 + 业务码 59999，绝不泄漏堆栈或密钥。"""

    @client.app.get("/_probe_unhandled")
    def _probe():
        raise RuntimeError("secret-should-not-leak")

    resp = _raw(client).get("/_probe_unhandled")
    _assert_envelope(resp, 500, ErrorCode.UNKNOWN)
    assert "secret-should-not-leak" not in resp.text
    assert "Traceback" not in resp.text
