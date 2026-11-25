"""本地文件系统存储后端。"""

import logging
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from app.core.exceptions import AppException
from app.core.response import ErrorCode

logger = logging.getLogger(__name__)


class LocalStorageBackend:
    """将文档存于 `root_dir / <storage_key>` 的本地存储实现。"""

    backend_name = "local"

    def __init__(self, root_dir: Path) -> None:
        self._root = Path(root_dir).resolve()

    def _resolve(self, storage_key: str) -> Path:
        """把 storage_key 安全映射到 root_dir 内，阻断路径穿越。"""
        clean = storage_key.lstrip("/\\")
        target = (self._root / clean).resolve()
        try:
            target.relative_to(self._root)
        except ValueError as exc:
            raise AppException(ErrorCode.FILE_ERROR, "非法的存储路径") from exc
        return target

    def resolve_path(self, storage_key: str) -> Path:
        return self._resolve(storage_key)

    def put_bytes(self, storage_key: str, data: bytes) -> str:
        target = self._resolve(storage_key)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            target.write_bytes(data)
        except OSError as exc:
            logger.exception("本地存储写入失败 key=%s", storage_key)
            raise AppException(ErrorCode.FILE_ERROR, "文件保存失败，请稍后重试") from exc
        return str(target)

    def get_bytes(self, storage_key: str) -> bytes:
        target = self._resolve(storage_key)
        if not target.is_file():
            raise AppException(ErrorCode.NOT_FOUND, "原文件不存在或已被清理")
        try:
            return target.read_bytes()
        except OSError as exc:
            logger.exception("本地存储读取失败 key=%s", storage_key)
            raise AppException(ErrorCode.FILE_ERROR, "原文件读取失败，请稍后重试") from exc

    @contextmanager
    def open_local_path(self, storage_key: str) -> Iterator[Path]:
        target = self._resolve(storage_key)
        if not target.is_file():
            raise AppException(ErrorCode.NOT_FOUND, "原文件不存在或已被清理")
        yield target

    def delete(self, storage_key: str) -> bool:
        try:
            target = self._resolve(storage_key)
            target.unlink(missing_ok=True)
            # 顺手清理空知识库目录
            parent = target.parent
            if parent != self._root and parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning("本地存储删除失败 key=%s err=%s", storage_key, exc)
            return False

    def exists(self, storage_key: str) -> bool:
        try:
            return self._resolve(storage_key).is_file()
        except AppException:
            return False
