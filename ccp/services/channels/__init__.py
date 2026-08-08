"""Channels 频道通知子系统。对应原版 src/bridge/(channels 部分)+ packages/weixin/。

MCP 推送外部消息(飞书/Slack/Discord/微信)到会话。inbound 消息 -> session 通知。
provider 为各 IM 的 webhook 接收器(端口 stub,仅 dispatch 接口 + 文本透传)。

接入路径(对齐原版 channelNotification.ts):
- MCP server 经 notifications/claude/channel 推消息 -> MCPClient.on_notification
  -> ChannelDispatcher.enqueue_channel_message(wrap 成 <channel> 标签 + 入队)
- SleepTool 轮询 has_channel_messages(),有则 drain + 唤醒(对应原版 hasCommandsInQueue)
- 模型见 <channel> 标签决定回复工具(channel 的 MCP 工具 / SendMessage)
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Callable

PROVIDERS = ("feishu", "slack", "discord", "weixin")

# 对应原版 channelNotification.ts SAFE_META_KEY:meta key 须为纯标识符
# (crafted key 如 x="" injected="y 会破坏属性结构)。比 XML spec 严但够用。
_SAFE_META_KEY = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")


def is_channels_enabled() -> bool:
    """channels 总开关。原版恒 on(依赖 OAuth/allowlist);复刻简化为 env 门控
    (CCP_ENABLE_CHANNELS=1),默认 off。"""
    return os.environ.get("CCP_ENABLE_CHANNELS", "").lower() in ("1", "true", "yes", "on")


def escape_xml_attr(s: str) -> str:
    """XML 属性值转义。对应原版 escapeXmlAttr(& < > " ')。"""
    return (
        str(s)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def wrap_channel_message(
    server_name: str,
    content: str,
    meta: dict | None = None,
    *,
    tag: str = "channel",
) -> str:
    """把 channel 消息包成 <channel source="...">content</channel>。
    对应原版 wrapChannelMessage:meta key 过滤 SAFE_META_KEY + value XML 转义。"""
    from ccp.services.mcp.protocol import CHANNEL_TAG

    use_tag = tag or CHANNEL_TAG
    attrs = f' source="{escape_xml_attr(server_name)}"'
    if meta:
        for k, v in meta.items():
            if _SAFE_META_KEY.match(str(k)):
                attrs += f' {k}="{escape_xml_attr(v)}"'
    return f"<{use_tag}{attrs}>\n{content}\n</{use_tag}>"


@dataclass
class InboundMessage:
    """外部渠道入站消息。对应原版 inbound message 形状。"""
    provider: str  # feishu|slack|discord|weixin
    channel: str  # 频道/群标识
    sender: str  # 发送者
    text: str  # 消息文本
    timestamp: float = 0.0
    raw: dict = field(default_factory=dict)


class ChannelDispatcher:
    """对应原版 channels 通知分发。把 inbound 消息转为 session 通知。"""

    def __init__(self) -> None:
        self._subscribers: list[Callable[[InboundMessage], None]] = []
        self._history: list[InboundMessage] = []
        # 待注入会话的 <channel> 消息队列(供 SleepTool drain,对应原版 command queue)
        self._pending_wrapped: list[str] = []

    def subscribe(self, callback: Callable[[InboundMessage], None]) -> None:
        self._subscribers.append(callback)

    def dispatch(self, msg: InboundMessage) -> None:
        """把入站消息推给所有订阅者(如 engine 的 add_notification)。"""
        self._history.append(msg)
        text = f"[{msg.provider}:{msg.channel}] {msg.sender}: {msg.text}"
        for cb in self._subscribers:
            try:
                cb(msg)
            except Exception:
                pass

    def enqueue_channel_message(
        self,
        server_name: str,
        content: str,
        meta: dict | None = None,
    ) -> str:
        """wrap 成 <channel> 标签并入队(供 SleepTool 唤醒后 drain)。
        同时 dispatch InboundMessage 给订阅者。对应原版 channel notification
        -> wrapChannelMessage -> enqueue -> SleepTool hasCommandsInQueue 唤醒。"""
        wrapped = wrap_channel_message(server_name, content, meta)
        self._pending_wrapped.append(wrapped)
        # 也通知订阅者(如 UI 显示来源)
        self.dispatch(InboundMessage(
            provider=server_name,
            channel=str(meta.get("chat_id", "default")) if meta else "default",
            sender=str(meta.get("user", "unknown")) if meta else "unknown",
            text=content,
            raw=meta or {},
        ))
        return wrapped

    def has_channel_messages(self) -> bool:
        """是否有待处理的 channel 消息(供 SleepTool 轮询)。"""
        return bool(self._pending_wrapped)

    def drain_channel_messages(self) -> list[str]:
        """取出并清空待处理的 <channel> 消息。供 SleepTool 唤醒后注入会话。"""
        out = self._pending_wrapped
        self._pending_wrapped = []
        return out

    @property
    def history(self) -> list[InboundMessage]:
        return list(self._history)


_DISPATCHER: ChannelDispatcher | None = None


def get_channel_dispatcher() -> ChannelDispatcher:
    global _DISPATCHER
    if _DISPATCHER is None:
        _DISPATCHER = ChannelDispatcher()
    return _DISPATCHER


def parse_provider_payload(provider: str, payload: dict) -> InboundMessage:
    """各 provider webhook payload -> InboundMessage(简化统一提取)。
    对应原版各 IM 的 message adapter。"""
    text = payload.get("text") or payload.get("content") or ""
    msg = payload.get("message")
    if isinstance(msg, dict):
        text = text or msg.get("text", "")
    return InboundMessage(
        provider=provider,
        channel=str(payload.get("channel", payload.get("group", "default"))),
        sender=str(payload.get("user", payload.get("sender", "unknown"))),
        text=str(text or payload.get("raw_text", "")),
        raw=payload,
    )


__all__ = [
    "PROVIDERS",
    "is_channels_enabled",
    "escape_xml_attr",
    "wrap_channel_message",
    "InboundMessage",
    "ChannelDispatcher",
    "get_channel_dispatcher",
    "parse_provider_payload",
]
