"""多渠道接入适配层（Web / 企微 / 飞书 / 钉钉等）。"""

from app.channels.base import ChannelAdapter, ChannelReply, WebChannelAdapter

__all__ = ["ChannelAdapter", "ChannelReply", "WebChannelAdapter"]
