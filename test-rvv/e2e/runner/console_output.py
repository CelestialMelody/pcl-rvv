"""交互终端摘要与构建进度；机器输出始终保持独立。

输出语汇与 pcl-rvv-workbench 的 `docs/console-output.md` 对齐：状态标记大写、定宽，
`[OK]` / `[FAIL]` / `[RUN]` / `[PASS]` 只表达结果，说明与路径属于 artifact。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any, Mapping, TextIO

from runner.terminal_progress import (
    color_enabled, format_progress, terminal_columns, truncate_middle,
)

# Ninja prints "[3/10] ..." and the remote benchmark script prints
# "[RUN 3/10] frame-0002 baseline -> candidate". Both are progress, not results, so
# neither reaches the terminal as a line of its own.
_STAGE_PROGRESS = re.compile(r"^\[(?:RUN )?(\d+)/(\d+)\]\s*(.*)$")


def _mode(name: str, default: str = "auto") -> str:
    value = os.environ.get(name, default).strip().lower()
    return value if value in {"auto", "always", "human", "json", "never", "off"} else default


def human_output_enabled(stream: TextIO = sys.stdout) -> bool:
    """Human output is the default, including for a redirected stream.

    A saved run log is read by a person; defaulting to JSON whenever stdout is not a
    terminal turns every captured log into machine envelopes. Machine consumers ask
    for JSON explicitly with ``PCL_E2E_OUTPUT_FORMAT=json``.
    """

    mode = _mode("PCL_E2E_OUTPUT_FORMAT")
    if mode in {"always", "human"}:
        return True
    if mode == "json":
        return False
    if mode in {"never", "off"}:
        return False
    return True


def progress_enabled(stream: TextIO = sys.stderr) -> bool:
    mode = _mode("PCL_E2E_PROGRESS")
    if mode == "always":
        return True
    if mode in {"never", "off"}:
        return False
    return bool(getattr(stream, "isatty", lambda: False)())


def display_path(path: Path | str, *, tail: int = 3) -> str:
    """Render a path for a status line: relative when it is below the cwd.

    An absolute path is longer than the useful part, differs on every machine, and
    cannot be copied into a note. Outside the cwd only the last segments are kept.
    """

    candidate = Path(path)
    try:
        relative = candidate.resolve().relative_to(Path.cwd().resolve())
        return str(relative)
    except (OSError, ValueError):
        pass
    parts = candidate.parts
    if len(parts) <= tail:
        return str(candidate)
    return str(Path("…").joinpath(*parts[-tail:]))


def format_stage(*, step: int, total: int, label: str) -> str:
    if total < 1 or step < 1 or step > total:
        raise ValueError("stage step must be within 1..total")
    return f"[RUN]  {label}  ({step}/{total})"


def emit_success(payload: Mapping[str, Any], *, human_message: str,
                 stream: TextIO = sys.stdout,
                 human: bool | None = None) -> None:
    use_human = human_output_enabled(stream) if human is None else human
    if use_human:
        print(f"[OK]   {human_message}", file=stream)
    else:
        print(json.dumps(dict(payload), ensure_ascii=False, sort_keys=True), file=stream)


# --- palette: mid-tone only, readable on light *and* dark backgrounds ---
# Copied from pcl-rvv-workbench `benchmark_report.py` so both tools look the same.
MUTED = "\x1b[38;2;138;147;163m"   # neutral chrome
STD = "\x1b[38;2;138;147;163m"     # baseline series: deliberately neutral
RVV = "\x1b[38;2;109;151;251m"     # optimized series: mid blue
ACCENT = "\x1b[38;2;221;89;85m"    # median / emphasis: mid red
WARN = "\x1b[38;2;199;139;56m"     # regression: amber
OK = "\x1b[38;2;76;155;107m"       # success marker
FAIL = "\x1b[38;2;221;89;85m"      # failure marker
BOLD = "\x1b[1m"
RESET = "\x1b[0m"


def style(text: str, *codes: str, color: bool) -> str:
    if not color or not codes:
        return text
    return "".join(codes) + text + RESET


def color_enabled(stream: TextIO | None = None) -> bool:
    """Colour follows the same policy as the workbench: off for a saved artifact."""

    target = sys.stdout if stream is None else stream
    mode = os.environ.get("PCL_E2E_COLOR", "auto").strip().lower()
    if mode == "always":
        return True
    if mode in {"never", "off"}:
        return False
    if "NO_COLOR" in os.environ:
        return False
    if os.environ.get("TERM", "").strip().lower() == "dumb":
        return False
    return bool(getattr(target, "isatty", lambda: False)())

def format_status(marker: str, phase: str, subject: str = "", *,
                  detail: str | None = None, elapsed: float | None = None,
                  color: bool = False) -> str:
    """One status line in the shared grammar: ``[OK]   phase   subject: detail``.

    The marker is six columns and the phase eight, matching
    ``pcl-rvv-workbench/docs/console-output.md``. Elapsed time is parenthesised and
    only shown from one second up.
    """

    tint = {"[OK]": (OK,), "[PASS]": (OK,), "[FAIL]": (FAIL,),
            "[WARN]": (WARN,), "[INFO]": (MUTED,), "[RUN]": (MUTED,)}.get(marker, ())
    line = f"{style(f'{marker:<6}', *tint, color=color)} {phase:<8}{subject}"
    if detail:
        line += f"{': ' if subject else ''}{detail}"
    if elapsed is not None and elapsed >= 1:
        line += f" ({int(elapsed) // 60:02d}:{int(elapsed) % 60:02d})"
    return line.rstrip()


def emit_step(marker: str, phase: str, subject: str = "", *,
              detail: str | None = None, elapsed: float | None = None,
              stream: TextIO | None = None) -> None:
    # Resolve sys.stdout at call time: a default argument would bind the stream that
    # existed at import and silently escape a redirect.
    target = sys.stdout if stream is None else stream
    print(format_status(marker, phase, subject, detail=detail, elapsed=elapsed,
                        color=color_enabled(target)),
          file=target, flush=True)


def emit_error(payload: Mapping[str, Any], *,
               stream: TextIO | None = None,
               human: bool | None = None) -> None:
    """Report a failure: one human line by default, the JSON envelope on request.

    A preflight failure used to print only the machine envelope, so a reader saw
    ``{"category": "preflight_error", ...}`` instead of what went wrong and what to
    do about it. Machine consumers set ``PCL_E2E_OUTPUT_FORMAT=json``.
    """

    target = sys.stderr if stream is None else stream
    use_human = human_output_enabled(target) if human is None else human
    if not use_human:
        print(json.dumps(dict(payload), ensure_ascii=False, sort_keys=True), file=target)
        return
    message = str(payload.get("message") or payload.get("category") or "command failed")
    print(f"[FAIL] {message}", file=target)


class ProgressDisplay:
    def __init__(self, label: str, *, activity: str = "Working",
                 stream: TextIO | None = None, phase: str = "step") -> None:
        self.label = label
        self.phase = phase
        self.activity = activity
        self.stream = stream if stream is not None else sys.stderr
        self.enabled = progress_enabled(self.stream)
        self.started = time.monotonic()
        self.completed: int | None = None
        self.total: int | None = None
        self.pulse_count = 0
        self.last_render = 0.0
        self.terminal_width = terminal_columns()
        self.color = color_enabled(self.stream)

    def observe(self, line: str) -> bool:
        """Consume one child-output line; return True when it was progress only."""

        stage = _STAGE_PROGRESS.match(line)
        if stage is not None:
            self.completed, self.total = int(stage.group(1)), int(stage.group(2))
            self.render(force=True)
            return True
        return False

    def set_total(self, total: int) -> None:
        self.total = total

    def advance(self, completed: int, *, label: str | None = None) -> None:
        self.completed = completed
        if label is not None:
            self.label = label
        self.render(force=True)

    def render(self, *, force: bool = False) -> None:
        if not self.enabled:
            return
        now = time.monotonic()
        if not force and now - self.last_render < 0.2:
            return
        self.pulse_count += 1
        text = format_progress(
            label=self.label, completed=self.completed, total=self.total,
            elapsed_seconds=now - self.started, pulse=self.pulse_count,
            terminal_width=self.terminal_width, color=self.color,
            activity=self.activity)
        print(f"\r\x1b[2K{text}", end="", file=self.stream, flush=True)
        self.last_render = now

    def finish(self, *, success: bool) -> None:
        if not self.enabled:
            return
        elapsed = time.monotonic() - self.started
        line = format_status("[OK]" if success else "[FAIL]", self.phase, self.label,
                             elapsed=elapsed)
        # The label is the only variable part; truncate it, never the columns.
        room = max(8, self.terminal_width - (len(line) - len(self.label)))
        if len(self.label) > room:
            line = line.replace(self.label, truncate_middle(self.label, room), 1)
        print(f"\r\x1b[2K{line}", file=self.stream, flush=True)
