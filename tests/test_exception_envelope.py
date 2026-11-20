"""HTTP 恒 200 约定的守卫：四类异常处理器都必须回标准信封。

为什么不改成真实 HTTP 状态码（决策见 README「错误码分段」）：
  · 前端 `api/http.js` 的响应拦截器只看 `body.code`，并刻意把 `code === 40100`
    单独处理成"清 token + 回登录页"—— 改成 401 会让它走 HTTP 错误分支，
    丢掉这个专属动作。
  · `/health` 的监控契约明写"监控/探活脚本靠 body 里的 code 判定"——
    把依赖故障改成 5xx，等于单方面改动一个对外承诺。
  · SSE 的两条例外已经把"状态码改不了"这件事说透了，全站再翻一遍代价远大于收益。

`test_auth.py::test_unhandled_exception_stays_in_envelope` 已经钉住第 4 类
（未捕获异常）。这里补齐另外三类，让"四个 handler 全都守约"成为一处可查的事实：
哪天有人把某个 handler 顺手改成 `status_code=500`，对应的那条会立刻红。
"""

from starlette.testclient import TestClient

from app.core.exceptions import AppException
from app.core.response import ErrorCode


def _raw(client) -> TestClient:
    """raise_server_exceptions=False：看到 handler 真正返回的响应，
    而不是 TestClient 把未捕获异常重新抛出来。"""
    return TestClient(client.app, raise_server_exceptions=False)


def _assert_envelope(resp, code: int) -> None:
    assert resp.status_code == 200, "HTTP 恒 200，业务码在 body.code"
    body = resp.json()
    assert set(body) == {"code", "message", "data"}, body
    assert body["code"] == code, body
    assert isinstance(body["message"], str) and body["message"], body


def test_app_exception_handler_returns_200(client):
    """业务异常处理器（AppException）。"""

    @client.app.get("/_probe_app_exception")
    def _probe():
        raise AppException(ErrorCode.FORBIDDEN, "没权限")

    _assert_envelope(_raw(client).get("/_probe_app_exception"), ErrorCode.FORBIDDEN)


def test_validation_handler_returns_200(client):
    """参数校验处理器（RequestValidationError）。"""

    @client.app.get("/_probe_validation/{num}")
    def _probe(num: int):
        return {"num": num}

    _assert_envelope(
        _raw(client).get("/_probe_validation/not-an-int"), ErrorCode.PARAM_ERROR
    )


def test_http_exception_handler_returns_200(client):
    """HTTP 异常处理器（StarletteHTTPException，例：404）。"""
    _assert_envelope(
        _raw(client).get("/_definitely_not_a_route_9f3a"), ErrorCode.NOT_FOUND
    )


def test_unhandled_exception_handler_returns_200(client):
    """兜底处理器（Exception）—— 与 test_auth.py 那条同源，集中在这里成一套。"""

    @client.app.get("/_probe_unhandled")
    def _probe():
        raise RuntimeError("secret-should-not-leak")

    resp = _raw(client).get("/_probe_unhandled")
    _assert_envelope(resp, ErrorCode.UNKNOWN)
    assert "secret-should-not-leak" not in resp.text
    assert "Traceback" not in resp.text
