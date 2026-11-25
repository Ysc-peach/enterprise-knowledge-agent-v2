"""S3 / MinIO / OSS 兼容对象存储后端（延迟导入 boto3）。"""

import logging
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from app.core.exceptions import AppException
from app.core.response import ErrorCode

logger = logging.getLogger(__name__)


class S3StorageBackend:
    """S3 兼容存储实现。默认不强依赖 boto3，仅在 STORAGE_BACKEND=s3 时加载。"""

    backend_name = "s3"

    def __init__(
        self,
        *,
        bucket: str,
        endpoint_url: str = "",
        access_key: str = "",
        secret_key: str = "",
        region: str = "us-east-1",
        prefix: str = "documents",
        client: Any = None,
    ) -> None:
        if not bucket:
            raise AppException(ErrorCode.FILE_ERROR, "启用 S3 存储时必须配置 S3_BUCKET")
        self._bucket = bucket
        self._endpoint_url = endpoint_url or None
        self._access_key = access_key or None
        self._secret_key = secret_key or None
        self._region = region or "us-east-1"
        self._prefix = prefix.strip("/")
        self._client = client

    def _get_client(self):
        if self._client is not None:
            return self._client
        try:
            import boto3
        except ImportError as exc:
            raise AppException(
                ErrorCode.FILE_ERROR,
                "未安装 boto3，无法使用 S3 存储后端（请安装 boto3 或改用 STORAGE_BACKEND=local）",
            ) from exc
        kwargs: dict[str, Any] = {"region_name": self._region}
        if self._endpoint_url:
            kwargs["endpoint_url"] = self._endpoint_url
        if self._access_key and self._secret_key:
            kwargs["aws_access_key_id"] = self._access_key
            kwargs["aws_secret_access_key"] = self._secret_key
        self._client = boto3.client("s3", **kwargs)
        return self._client

    def _full_key(self, storage_key: str) -> str:
        clean = storage_key.lstrip("/")
        return f"{self._prefix}/{clean}" if self._prefix else clean

    def put_bytes(self, storage_key: str, data: bytes) -> str:
        key = self._full_key(storage_key)
        try:
            self._get_client().put_object(Bucket=self._bucket, Key=key, Body=data)
        except Exception as exc:  # noqa: BLE001
            logger.exception("S3 上传失败 bucket=%s key=%s", self._bucket, key)
            raise AppException(ErrorCode.FILE_ERROR, "文件上传对象存储失败，请稍后重试") from exc
        return f"s3://{self._bucket}/{key}"

    def get_bytes(self, storage_key: str) -> bytes:
        key = self._full_key(storage_key)
        try:
            resp = self._get_client().get_object(Bucket=self._bucket, Key=key)
            return resp["Body"].read()
        except Exception as exc:  # noqa: BLE001
            logger.warning("S3 读取失败 bucket=%s key=%s err=%s", self._bucket, key, exc)
            raise AppException(ErrorCode.NOT_FOUND, "原文件不存在或读取失败") from exc

    @contextmanager
    def open_local_path(self, storage_key: str) -> Iterator[Path]:
        data = self.get_bytes(storage_key)
        suffix = Path(storage_key).suffix or ".bin"
        with tempfile.NamedTemporaryFile(prefix="kb_s3_", suffix=suffix, delete=False) as tmp:
            tmp.write(data)
            tmp_path = Path(tmp.name)
        try:
            yield tmp_path
        finally:
            tmp_path.unlink(missing_ok=True)

    def delete(self, storage_key: str) -> bool:
        key = self._full_key(storage_key)
        try:
            self._get_client().delete_object(Bucket=self._bucket, Key=key)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("S3 删除失败 bucket=%s key=%s err=%s", self._bucket, key, exc)
            return False

    def exists(self, storage_key: str) -> bool:
        key = self._full_key(storage_key)
        try:
            self._get_client().head_object(Bucket=self._bucket, Key=key)
            return True
        except Exception:  # noqa: BLE001
            return False
