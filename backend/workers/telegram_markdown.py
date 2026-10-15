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


def code_table(columns, rows) -> str:
    """Render a fixed-width table and wrap it in a Telegram code block."""
    definitions = [(str(header), str(justification).lower()) for header, justification in columns]
    if not definitions or any(justification not in {"left", "right"} for _, justification in definitions):
        raise ValueError("table columns require left or right justification")
    values = [[str(value) for value in row] for row in rows]
    if any(len(row) != len(definitions) for row in values):
        raise ValueError("table rows must match the column count")
    widths = []
    for index, (header, _) in enumerate(definitions):
        column_values = [row[index] for row in values]
        width = max([len(header), *(len(value) for value in column_values)])
        if column_values and len({len(value) for value in column_values}) == 1:
            width += 2
        widths.append(width)

    def render(row):
        cells = []
        for value, (_, justification), width in zip(row, definitions, widths):
            cells.append(value.rjust(width) if justification == "right" else value.ljust(width))
        # Width padding and the separator can accumulate into large visual gaps.
        # Telegram's monospace block remains easier to scan when every gap is
        # capped at the two-space column separator requested by the UI.
        return re.sub(r" {3,}", "  ", "  ".join(cells)).rstrip()

    return code_block("\n".join([render([header for header, _ in definitions]), *(render(row) for row in values)]))
