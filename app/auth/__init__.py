"""认证提供者扩展层（AuthProvider 协议 + 本地密码实现 + 外部 SSO 预留）。"""

from app.auth.providers import (
    AuthContext,
    AuthProvider,
    LocalPasswordProvider,
    default_auth_provider,
)

__all__ = [
    "AuthContext",
    "AuthProvider",
    "LocalPasswordProvider",
    "default_auth_provider",
]
