"""Reusable, dependency-free terminal progress rendering.

This module imports only Python's standard library and can be copied into
another project. It intentionally knows nothing about PCL, Make, evidence,
or application semantics. Callers provide an activity, label, optional numeric progress,
and a stream; the renderer handles spinner frames, terminal width, middle
truncation, right-aligned elapsed time, and TTY-safe ANSI color.
"""

from __future__ import annotations

import os
import shutil
import unicodedata
from typing import TextIO


SPINNER = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
ANSI_GREEN = "\x1b[32m"
ANSI_DIM = "\x1b[2m"
ANSI_RESET = "\x1b[0m"


def display_width(value: str) -> int:
    """Return approximate terminal cells, accounting for wide Unicode text."""

    return sum(0 if unicodedata.combining(char) else
               2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1
               for char in value if char not in "\r\n")


def truncate_middle(value: str, limit: int) -> str:
    """Keep both ends of a label when the terminal cannot fit its middle."""

    if limit <= 0:
        return ""
    if display_width(value) <= limit:
        return value
    if limit <= 3:
        return "." * limit
    left = max(1, (limit - 1) // 2)
    right = max(1, limit - 1 - left)
    left_text = value[:left]
    right_text = value[-right:]
    while display_width(left_text) > left:
        left_text = left_text[:-1]
    while display_width(right_text) > right:
        right_text = right_text[1:]
    return f"{left_text}…{right_text}"


def color_enabled(stream: TextIO, *, color: bool | None = None) -> bool:
    if color is not None:
        return color
    mode = os.environ.get("PCL_E2E_COLOR", "auto").strip().lower()
    if mode == "always":
        return True
    if mode in {"never", "off"}:
        return False
    if os.environ.get("NO_COLOR") is not None:
        return False
    if os.environ.get("TERM", "").strip().lower() == "dumb":
        return False
    return bool(getattr(stream, "isatty", lambda: False)())


def _elapsed(seconds: float) -> str:
    value = max(0, int(seconds))
    return f"{value // 60:02d}:{value % 60:02d}"


def _bar(completed: int, total: int, width: int) -> str:
    """ASCII arrow track: ``[===>      ]``.

    Colour never changes the shape. A coloured terminal and a saved log must show
    the same bar, otherwise a screenshot and a log disagree about the same run.
    Colour only tints the completed part (see ``format_progress``).
    """

    width = max(8, width)
    ratio = min(1.0, max(0.0, completed / total))
    filled = min(width, max(0, int(ratio * width)))
    if filled == 0:
        progress = ""
    elif completed >= total:
        progress = "=" * filled
    else:
        progress = "=" * (filled - 1) + ">"
    return f"[{progress}{' ' * (width - filled)}]"


def format_progress(*, label: str, completed: int | None, total: int | None,
                    elapsed_seconds: float, width: int = 20,
                    terminal_width: int = 100, pulse: int = 0,
                    color: bool = False, activity: str = "Working") -> str:
    """Render one line; elapsed time is always right-aligned."""

    terminal_width = max(24, terminal_width)
    elapsed = _elapsed(elapsed_seconds)
    activity_text = activity.strip() or "Working"
    known = completed is not None and total is not None and total > 0
    if known:
        count = f"[{completed}/{total}]"
        track = _bar(completed, total, width)
        prefix = f"{activity_text}  {track} {count}"
    else:
        prefix = f"{SPINNER[pulse % len(SPINNER)]} {activity_text}"

    time_suffix = f"  {elapsed}"
    separators = 2
    available_label = terminal_width - display_width(prefix) - display_width(time_suffix) - separators
    if available_label < 8 and known:
        prefix = f"{activity_text} {count}"
        available_label = terminal_width - display_width(prefix) - display_width(time_suffix) - separators
    if available_label < 1:
        reserved = display_width(time_suffix) + (display_width(count) + 1 if known else 2)
        activity_text = truncate_middle(activity_text, max(1, terminal_width - reserved))
        prefix = (f"{activity_text} {count}" if known
                  else f"{SPINNER[pulse % len(SPINNER)]} {activity_text}")
        available_label = terminal_width - display_width(prefix) - display_width(time_suffix) - separators
    label_text = truncate_middle(label, max(0, available_label))
    line = f"{prefix}{'  ' + label_text if label_text else ''}"
    padding = max(0, terminal_width - display_width(line) - display_width(time_suffix))
    line = f"{line}{' ' * padding}{time_suffix}"
    if color:
        if known:
            ratio = min(1.0, max(0.0, completed / total))
            filled = min(width, max(0, int(ratio * width)))
            inner = track[1:-1]
            colored = (f"[{ANSI_GREEN}{inner[:filled]}{ANSI_RESET}"
                       f"{ANSI_DIM}{inner[filled:]}{ANSI_RESET}]")
            line = line.replace(track, colored, 1)
        if label_text:
            line = line.replace(label_text, f"{ANSI_DIM}{label_text}{ANSI_RESET}", 1)
    return line


def terminal_columns(default: int = 100) -> int:
    try:
        return max(24, shutil.get_terminal_size(fallback=(default, 24)).columns)
    except OSError:
        return default
