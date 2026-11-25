"""存储后端工厂：按 settings.STORAGE_BACKEND 返回本地或 S3 实现。"""

from app.config import settings
from app.core.exceptions import AppException
from app.core.response import ErrorCode
from app.storage.base import StorageBackend
from app.storage.local import LocalStorageBackend
from app.storage.s3 import S3StorageBackend


def get_storage_backend() -> StorageBackend:
    kind = (settings.STORAGE_BACKEND or "local").strip().lower()
    if kind == "local":
        return LocalStorageBackend(settings.upload_path)
    if kind == "s3":
        return S3StorageBackend(
            bucket=settings.S3_BUCKET,
            endpoint_url=settings.S3_ENDPOINT_URL,
            access_key=settings.S3_ACCESS_KEY,
            secret_key=settings.S3_SECRET_KEY,
            region=settings.S3_REGION,
            prefix=settings.S3_PREFIX,
        )
    raise AppException(ErrorCode.FILE_ERROR, f"不支持的存储后端配置：{settings.STORAGE_BACKEND}")


__all__ = ["LocalStorageBackend", "S3StorageBackend", "StorageBackend", "get_storage_backend"]
