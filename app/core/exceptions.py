import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.response import ErrorCode, error

logger = logging.getLogger(__name__)

# HTTP 状态码 -> 业务错误码。显式列出来，不搞隐式算术，
# 免得出现 "500 -> 50000 但 ErrorCode 里根本没定义" 这类情况。
_HTTP_STATUS_TO_ERROR_CODE: dict[int, int] = {
    400: ErrorCode.PARAM_ERROR,
    401: ErrorCode.UNAUTHORIZED,
    403: ErrorCode.FORBIDDEN,
    404: ErrorCode.NOT_FOUND,
    405: ErrorCode.METHOD_NOT_ALLOWED,
    409: ErrorCode.RESOURCE_LIMIT_EXCEEDED,
    422: ErrorCode.PARAM_ERROR,
    429: ErrorCode.TOO_MANY_REQUESTS,
    500: ErrorCode.SERVER_ERROR,
}

# 业务错误码 -> 标准 RESTful HTTP 状态码（V2.0 起同时返回真实 HTTP 状态码与 {code, message, data} 信封）。
_ERROR_CODE_TO_HTTP_STATUS: dict[int, int] = {
    ErrorCode.PARAM_ERROR: 400,
    ErrorCode.UNAUTHORIZED: 401,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.METHOD_NOT_ALLOWED: 405,
    ErrorCode.RESOURCE_LIMIT_EXCEEDED: 409,
    ErrorCode.TOO_MANY_REQUESTS: 429,
    ErrorCode.SERVER_ERROR: 500,
    ErrorCode.FILE_ERROR: 500,
    ErrorCode.DB_ERROR: 503,
    ErrorCode.REDIS_ERROR: 503,
    ErrorCode.MILVUS_ERROR: 503,
    ErrorCode.LLM_ERROR: 502,
    ErrorCode.TOOL_ERROR: 500,
    ErrorCode.EMBEDDING_ERROR: 502,
    ErrorCode.UNKNOWN: 500,
}


def http_status_for_code(code: int) -> int:
    """把业务错误码映射为标准 RESTful HTTP 状态码。"""
    if code in _ERROR_CODE_TO_HTTP_STATUS:
        return _ERROR_CODE_TO_HTTP_STATUS[code]
    if 40000 <= code < 50000:
        derived = code // 100
        if 400 <= derived < 500:
            return derived
        return 400
    return 500


def _map_http_status(status_code: int) -> int:
    """把 HTTP 状态码映射成业务错误码。

    表里没有的 4xx 按 status*100 兜底；5xx 和更奇怪的都归 UNKNOWN。
    """
    if status_code in _HTTP_STATUS_TO_ERROR_CODE:
        return _HTTP_STATUS_TO_ERROR_CODE[status_code]
    if 400 <= status_code < 500:
        return status_code * 100
    return ErrorCode.UNKNOWN


class AppException(Exception):
    """业务异常基类：抛出它，全局处理器统一转成标准 RESTful 响应。"""

    def __init__(
        self,
        code: int = ErrorCode.UNKNOWN,
        message: str = "服务异常",
        status_code: int | None = None,
    ):
        self.code = code
        self.message = message
        self.status_code = status_code if status_code is not None else http_status_for_code(code)
        super().__init__(message)


def register_exception_handlers(app: FastAPI) -> None:
    """把所有异常收敛成标准 RESTful HTTP 状态码 + 统一信封 {code, message, data}。"""

    @app.exception_handler(AppException)
    async def app_exception_handler(request: Request, exc: AppException):
        logger.warning(
            "业务异常 path=%s status=%s code=%s msg=%s",
            request.url.path, exc.status_code, exc.code, exc.message,
        )
        return JSONResponse(status_code=exc.status_code, content=error(exc.code, exc.message))

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, exc: RequestValidationError):
        # 参数校验失败：返回标准 HTTP 422，同时保留业务码 40000 兼容既有前端/测试口径
        detail = "; ".join(
            f"{'.'.join(str(x) for x in e.get('loc', []))}: {e.get('msg', '')}"
            for e in exc.errors()
        )
        logger.warning("参数异常 path=%s detail=%s", request.url.path, detail)
        return JSONResponse(status_code=422, content=error(ErrorCode.PARAM_ERROR, detail))

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException):
        code = _map_http_status(exc.status_code)
        logger.warning("HTTP异常 path=%s status=%s code=%s", request.url.path, exc.status_code, code)
        return JSONResponse(status_code=exc.status_code, content=error(code, str(exc.detail)))

    @app.exception_handler(Exception)
    async def global_handler(request: Request, exc: Exception):
        logger.exception("未捕获异常 path=%s", request.url.path)
        return JSONResponse(status_code=500, content=error(ErrorCode.UNKNOWN, "服务器内部错误"))
