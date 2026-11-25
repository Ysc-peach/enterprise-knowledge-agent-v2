"""文件存储后端协议（Local / S3 兼容对象存储）。"""

from contextlib import AbstractContextManager
from pathlib import Path
from typing import Protocol, runtime_checkable


@runtime_checkable
class StorageBackend(Protocol):
    """存储后端抽象：文档上传、后台解析、原文件下载与删除统一走此接口。"""

    backend_name: str

    def put_bytes(self, storage_key: str, data: bytes) -> str:
        """写入字节流，返回供本地或服务端记录的 URI / 绝对路径。"""
        ...

    def get_bytes(self, storage_key: str) -> bytes:
        """读取完整文件内容（用于原文件下载）。"""
        ...

    def open_local_path(self, storage_key: str) -> AbstractContextManager[Path]:
        """返回一个上下文管理器，yield 可供 loader 直接读取的本地文件路径。

        - LocalStorageBackend：直接 yield 真实磁盘路径（零拷贝）；
        - S3StorageBackend：下载到临时文件，上下文退出时自动清理。
        """
        ...

    def delete(self, storage_key: str) -> bool:
        """删除对象；不存在也返回 True，真实 I/O 失败记日志并返回 False。"""
        ...

    def exists(self, storage_key: str) -> bool:
        """判断对象是否存在。"""
        ...
