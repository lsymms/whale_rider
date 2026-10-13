"""Helpers for Telegram's supported MarkdownV2 subset."""
from __future__ import annotations

import re


ALERT_COLOR_MARKERS = {
    "red": "🔴", "orange": "🟠", "yellow": "🟡", "green": "🟢",
    "blue": "🔵", "purple": "🟣", "white": "⚪",
}


def escape_markdown(value: object) -> str:
    return re.sub(r"([_\*\[\]()~`>#+\-=|{}.!\\])", r"\\\1", str(value))


def alert_color_marker(value: object) -> str:
    color = str(value or "blue").strip().lower()
    if color not in ALERT_COLOR_MARKERS:
        raise ValueError(f"notification_color must be one of: {', '.join(ALERT_COLOR_MARKERS)}")
    return ALERT_COLOR_MARKERS[color]


def code_block(value: str) -> str:
    safe = value.replace("\\", "\\\\").replace("`", "\\`")
    return f"```\n{safe}\n```"
