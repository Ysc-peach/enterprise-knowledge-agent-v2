"""上传文件的校验、哈希与存储后端封装。

安全要点（三条，都是"不写就会出事"的）：
  ① **绝不使用客户端传来的文件名当磁盘路径**。文件名只存进数据库做展示，
     落盘名由 uuid 生成 —— 否则 ../../.env 这类文件名可以直接写到项目外。
  ② **边读边判大小并计算 SHA256**，不信 Content-Length。客户端可以谎报长度，
     也可以根本不带这个头；只在读的过程中累加才拦得住超大文件。
  ③ 按知识库分目录存（storage_key = `{kb_id}/{stored_name}`），并统一委托给
     `StorageBackend`（本地磁盘或 S3/MinIO 对象存储）。
"""

import hashlib
import logging
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from fastapi import UploadFile

from app.config import settings
from app.core.exceptions import AppException
from app.core.response import ErrorCode
from app.storage import get_storage_backend

logger = logging.getLogger(__name__)

READ_CHUNK = 1024 * 1024  # 每次读 1 MB
FILENAME_MAX_LENGTH = 255


@dataclass(frozen=True)
class SavedFile:
    stored_name: str
    file_path: Path
    file_type: str
    file_size: int
    content_hash: str
    storage_key: str


def _extension_of(filename: str) -> str:
    """取小写、不带点的扩展名。先用 Path().name 剥掉任何目录成分。"""
    name = Path(filename or "").name
    return Path(name).suffix.lower().lstrip(".")


def display_filename(filename: str) -> str:
    """客户端文件名规范化：剥掉路径成分，只留展示用的最后一段。"""
    return Path(filename or "").name


def validate_filename(filename: str) -> str:
    """校验文件名，返回规范化的 file_type；不通过抛 40000。"""
    if not filename or not filename.strip():
        raise AppException(ErrorCode.PARAM_ERROR, "文件名不能为空")

    name = display_filename(filename)
    if len(name) > FILENAME_MAX_LENGTH:
        raise AppException(
            ErrorCode.PARAM_ERROR,
            f"文件名过长（{len(name)} 字符），最多 {FILENAME_MAX_LENGTH} 个字符",
        )

    ext = _extension_of(name)
    allowed = settings.allowed_extensions_set
    if ext not in allowed:
        raise AppException(
            ErrorCode.PARAM_ERROR,
            f"不支持的文件类型 .{ext or '?'}，仅支持：{', '.join(sorted(allowed))}",
        )
    return ext


async def save_upload(upload: UploadFile, knowledge_base_id: int) -> SavedFile:
    """读取上传流（边读边判大小与 SHA256），写入当前 StorageBackend。"""
    file_type = validate_filename(upload.filename or "")

    stored_name = f"{uuid.uuid4().hex}.{file_type}"
    storage_key = f"{knowledge_base_id}/{stored_name}"
    max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024

    backend = get_storage_backend()
    hasher = hashlib.sha256()
    size = 0

    if backend.backend_name == "local":
        # 本地模式直接流式落盘，避免大文件占双倍内存
        target = backend.resolve_path(storage_key)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with target.open("wb") as fh:
                while True:
                    block = await upload.read(READ_CHUNK)
                    if not block:
                        break
                    size += len(block)
                    if size > max_bytes:
                        raise AppException(
                            ErrorCode.PARAM_ERROR,
                            f"文件超过大小上限 {settings.MAX_UPLOAD_SIZE_MB} MB",
                        )
                    hasher.update(block)
                    fh.write(block)
        except AppException:
            target.unlink(missing_ok=True)
            raise
        except OSError as e:
            target.unlink(missing_ok=True)
            logger.exception("写入上传文件失败 path=%s", target)
            raise AppException(ErrorCode.FILE_ERROR, "文件保存失败，请稍后重试") from e
        finally:
            await upload.close()

        if size == 0:
            target.unlink(missing_ok=True)
            raise AppException(ErrorCode.PARAM_ERROR, "文件内容为空")
        location = target
    else:
        buf = bytearray()
        try:
            while True:
                block = await upload.read(READ_CHUNK)
                if not block:
                    break
                size += len(block)
                if size > max_bytes:
                    raise AppException(
                        ErrorCode.PARAM_ERROR,
                        f"文件超过大小上限 {settings.MAX_UPLOAD_SIZE_MB} MB",
                    )
                hasher.update(block)
                buf.extend(block)
        finally:
            await upload.close()

        if size == 0:
            raise AppException(ErrorCode.PARAM_ERROR, "文件内容为空")
        uri = backend.put_bytes(storage_key, bytes(buf))
        location = Path(uri)

    content_hash = hasher.hexdigest()
    logger.info(
        "文件已保存 backend=%s kb_id=%s key=%s type=%s size=%s sha256=%s",
        backend.backend_name, knowledge_base_id, storage_key, file_type, size, content_hash[:12],
    )
    return SavedFile(
        stored_name=stored_name,
        file_path=location,
        file_type=file_type,
        file_size=size,
        content_hash=content_hash,
        storage_key=storage_key,
    )


def save_bytes(
    data: bytes, filename: str, knowledge_base_id: int
) -> SavedFile:
    """同步保存内存字节流（供 DocumentConnector / 内部导入链路复用）。"""
    file_type = validate_filename(filename)
    max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
    size = len(data)
    if size == 0:
        raise AppException(ErrorCode.PARAM_ERROR, "文件内容为空")
    if size > max_bytes:
        raise AppException(
            ErrorCode.PARAM_ERROR,
            f"文件超过大小上限 {settings.MAX_UPLOAD_SIZE_MB} MB",
        )
    stored_name = f"{uuid.uuid4().hex}.{file_type}"
    storage_key = f"{knowledge_base_id}/{stored_name}"
    backend = get_storage_backend()
    uri = backend.put_bytes(storage_key, data)
    return SavedFile(
        stored_name=stored_name,
        file_path=Path(uri),
        file_type=file_type,
        file_size=size,
        content_hash=hashlib.sha256(data).hexdigest(),
        storage_key=storage_key,
    )


def read_document_bytes(file_path: str | Path, storage_key: str | None = None) -> bytes:
    """按 storage_key（或兼容旧记录的 file_path）读取原文件字节。"""
    backend = get_storage_backend()
    if storage_key and backend.exists(storage_key):
        return backend.get_bytes(storage_key)
    path = Path(file_path)
    if path.is_file():
        return path.read_bytes()
    if storage_key:
        return backend.get_bytes(storage_key)
    raise AppException(ErrorCode.NOT_FOUND, "原文件不存在或已被清理")


@contextmanager
def open_document_local_path(
    file_path: str | Path, storage_key: str | None = None
) -> Iterator[Path]:
    """为解析器提供本地可读路径（兼容历史无 storage_key 记录与 S3 后端）。"""
    backend = get_storage_backend()
    if storage_key and (backend.backend_name != "local" or backend.exists(storage_key)):
        with backend.open_local_path(storage_key) as p:
            yield p
        return
    path = Path(file_path)
    if not path.is_file():
        raise AppException(ErrorCode.FILE_ERROR, "原文件不存在，无法解析")
    yield path


def delete_file(file_path: str | Path, storage_key: str | None = None) -> bool:
    """删除文件（优先走 StorageBackend，兼容老数据的绝对路径）。失败只记日志不抛异常。"""
    if storage_key:
        backend = get_storage_backend()
        if backend.backend_name != "local":
            return backend.delete(storage_key)
        if backend.exists(storage_key):
            return backend.delete(storage_key)

    path = Path(file_path)
    try:
        path.unlink(missing_ok=True)
        return True
    except OSError as e:
        logger.warning("删除文件失败 path=%s err=%s", path, e)
        return False


def delete_files(
    file_paths: list[str],
    storage_keys: list[str | None] | None = None,
) -> int:
    """批量删除文件（删知识库时连带清它的文档文件用）。返回成功删除的个数。"""
    deleted = 0
    keys = storage_keys if storage_keys is not None else [None] * len(file_paths)
    for p, key in zip(file_paths, keys):
        if (p or key) and delete_file(p, storage_key=key):
            deleted += 1
    return deleted


def remove_dir_if_empty(directory: Path) -> bool:
    """目录空了就删掉。知识库删完后残留的空 <uploads>/<kb_id>/ 目录没人回收。"""
    try:
        if directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()
            return True
    except OSError as e:
        logger.warning("删除空目录失败 dir=%s err=%s", directory, e)
    return False
