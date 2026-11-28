"""Portable bounds for client-supplied chat history."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


MAX_HISTORY_MESSAGES = 12
MAX_CONTEXT_BYTES = 1536
MESSAGE_OVERHEAD_BYTES = 32
MAX_REPLY_TOKENS = 256
MAX_CHAT_BODY_BYTES = 65536


@dataclass(frozen=True)
class ChatSettings:
    """Provider-neutral limits shared by HTTP validation and the Web UI."""

    max_history_messages: int = MAX_HISTORY_MESSAGES
    max_context_bytes: int = MAX_CONTEXT_BYTES
    max_reply_tokens: int = MAX_REPLY_TOKENS
    request_timeout_seconds: int = 120

    def __post_init__(self) -> None:
        bounds = {
            "max_history_messages": (1, 100),
            "max_context_bytes": (1, 32768),
            "max_reply_tokens": (1, 8192),
            "request_timeout_seconds": (1, 1800),
        }
        for name, (minimum, maximum) in bounds.items():
            value = getattr(self, name)
            if type(value) is not int or not minimum <= value <= maximum:
                raise ValueError(f"Invalid chat setting: {name}")

    @classmethod
    def from_mapping(cls, value: Any = None) -> ChatSettings:
        if value is None:
            return cls()
        if isinstance(value, cls):
            return value
        if not isinstance(value, Mapping):
            raise ValueError("Chat settings must be a mapping")
        if set(value) - set(cls.__dataclass_fields__):
            raise ValueError("Unknown chat setting")
        return cls(**value)

    def public_config(self) -> dict[str, int]:
        return {
            "max_history_messages": self.max_history_messages,
            "max_context_bytes": self.max_context_bytes,
            "message_overhead_bytes": MESSAGE_OVERHEAD_BYTES,
            "max_reply_tokens": self.max_reply_tokens,
            "request_timeout_ms": self.request_timeout_seconds * 1000,
        }


DEFAULT_CHAT_SETTINGS = ChatSettings()

_CONTEXT_LIMIT_MESSAGE = (
    "Conversation limit reached. Shorten your message or start a new conversation."
)


def _field(payload: Any, name: str, default: Any = None) -> Any:
    if isinstance(payload, Mapping):
        return payload.get(name, default)
    return getattr(payload, name, default)


def _content(item: Any) -> Any:
    if isinstance(item, Mapping):
        return item.get("content")
    return getattr(item, "content", None)


def _context_limit_error() -> dict[str, dict[str, str]]:
    """Return a fresh, input-free error envelope for all context limits."""

    return {
        "error": {
            "code": "context_limit",
            "message": _CONTEXT_LIMIT_MESSAGE,
        }
    }


def context_error(
    payload: Any, settings: ChatSettings = DEFAULT_CHAT_SETTINGS
) -> dict[str, dict[str, str]] | None:
    """Return a safe error envelope when supplied history exceeds its bounds.

    The byte budget counts UTF-8 content bytes plus a fixed framing allowance
    for every history message and the current message. It is deliberately a
    conservative, portable bound and is not an exact model-tokenizer estimate.
    Requests without history retain their existing sampling semantics.
    """

    history = _field(payload, "history")
    if history is None:
        return None
    if not isinstance(history, list) or len(history) > settings.max_history_messages:
        return _context_limit_error()

    max_tokens = _field(payload, "max_tokens")
    if max_tokens is not None and (
        type(max_tokens) is not int or not 1 <= max_tokens <= settings.max_reply_tokens
    ):
        return _context_limit_error()

    current = _field(payload, "message")
    if not isinstance(current, str) or not current.strip():
        return _context_limit_error()

    contents = [current]
    for item in history:
        value = _content(item)
        if not isinstance(value, str) or not value.strip():
            return _context_limit_error()
        contents.append(value)

    try:
        size = sum(
            len(value.encode("utf-8")) + MESSAGE_OVERHEAD_BYTES
            for value in contents
        )
    except UnicodeEncodeError:
        return _context_limit_error()

    if size > settings.max_context_bytes:
        return _context_limit_error()
    return None


def empty_response_error(finish_reason: Any, *, request_id: str) -> dict[str, str]:
    """Build a safe, stable API error for a completion with no visible text."""

    code = "empty_truncated" if finish_reason == "length" else "empty_response"
    return {
        "code": code,
        "message": ("The reply reached its length limit before returning visible text."
                    if code == "empty_truncated" else "The model returned no visible final answer."),
        "request_id": request_id,
    }


__all__ = [
    "ChatSettings",
    "MAX_CHAT_BODY_BYTES",
    "MAX_CONTEXT_BYTES",
    "MAX_HISTORY_MESSAGES",
    "MAX_REPLY_TOKENS",
    "MESSAGE_OVERHEAD_BYTES",
    "context_error",
    "empty_response_error",
]
