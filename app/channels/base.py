"""渠道适配器契约（Protocol）与默认 Web 实现。

设计目标：
  - 所有问答渠道（Web / 企业微信 / 飞书 / 钉钉 / Slack）都通过统一 `QaRequest` 进入 `qa_gateway`；
  - 渠道差异（请求解析、回复格式包装、签名校验）收敛在适配器层，不污染 RAG / Agent / FAQ 核心业务；
  - 默认提供 `WebChannelAdapter` 服务当前 Web 前端，未来扩展 IM 机器人只需新增适配器并挂载 webhook 路由。
"""

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable


@dataclass(frozen=True)
class ChannelReply:
    """渠道无关的问答回复载体。"""

    data: dict[str, Any]
    message: str = "ok"
    from_faq: bool = False


@runtime_checkable
class ChannelAdapter(Protocol):
    """渠道适配器协议。"""

    channel_name: str

    def format_reply(self, reply: ChannelReply) -> dict[str, Any]:
        """把统一的 ChannelReply 格式化为目标渠道的响应结构。"""
        ...


class WebChannelAdapter:
    """Web 前端适配器（统一 `{code, message, data}` 信封）。"""

    channel_name = "web"

    def format_reply(self, reply: ChannelReply) -> dict[str, Any]:
        from app.core.response import success

        return success(reply.data, reply.message)
