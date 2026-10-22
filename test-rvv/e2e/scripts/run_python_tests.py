#!/usr/bin/env python3
"""运行 Python 合同测试套件，并在交互终端显示单行进度条。

本文件做什么：
`make test_python` 通过它发现并运行 `tests/test_*.py`。默认只输出摘要、跳过原因和失败详情；
如果标准输出是交互终端（interactive terminal，可直接看到刷新的终端），还会在同一行刷新
uv 风格连字符轨道、已完成/总数、当前测试名和耗时，让使用者看到套件确实在前进，而不是长时间没有输出。
它不采集原始日志，也不改变任何测试语义。

进度条只服务于人眼观察：一旦标准输出被管道或日志重定向（非交互），脚本自动退回纯摘要输出，
不写入回车控制符，避免污染日志和证据文件。
"""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import sys
import time
import unittest

E2E_ROOT = Path(__file__).resolve().parents[1]
if str(E2E_ROOT) not in sys.path:
    sys.path.insert(0, str(E2E_ROOT))

from runner.console_output import format_progress
from runner.terminal_progress import color_enabled


def _is_interactive(stream) -> bool:
    """判断输出流是否为交互终端；不可判定时按非交互处理。"""
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError):
        return False


def _progress_line(completed: int, total: int, name: str, width: int,
                   elapsed_seconds: float, *, color: bool = False) -> str:
    """把一次测试开始渲染成单行进度条文本。"""
    return format_progress(
        label=name, completed=completed, total=total,
        elapsed_seconds=elapsed_seconds, width=20,
        terminal_width=width, color=color, activity="Testing")


class ProgressResult(unittest.TextTestResult):
    """在交互终端逐条刷新进度条；非交互输出只保留摘要与失败详情。"""

    def __init__(self, stream, descriptions: bool, verbosity: int, total: int) -> None:
        super().__init__(stream, descriptions, verbosity)
        self.total = total
        self.completed = 0
        self.started = time.monotonic()
        # verbosity >= 2 时 unittest 自己逐条打印测试名，不再叠加进度条。
        self.interactive = _is_interactive(stream) and verbosity < 2
        self.color = self.interactive and color_enabled(stream)
        try:
            self.width = shutil.get_terminal_size(fallback=(100, 24)).columns
        except OSError:
            self.width = 100

    def startTest(self, test: unittest.TestCase) -> None:
        super().startTest(test)
        if not self.interactive or self.total <= 0:
            return
        self.completed += 1
        name = test.id().split(".", 1)[-1]
        line = _progress_line(
            self.completed, self.total, name, self.width,
            time.monotonic() - self.started, color=self.color)
        # \r 回到行首覆盖上一条进度，\x1b[K 清掉可能残留的旧字符。
        self.stream.write(f"\r{line}\x1b[K")
        self.stream.flush()

    def stopTestRun(self) -> None:
        super().stopTestRun()
        # 结束进度行，让随后的摘要从新的一行开始。
        if self.interactive and self.total > 0:
            self.stream.write("\x1b[K\n")
            self.stream.flush()


class _Runner(unittest.TextTestRunner):
    """把测试总数传给结果对象，用于显示 `已完成/总数`。"""

    def __init__(self, *args, total: int = 0, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._total = total

    def _makeResult(self) -> ProgressResult:
        return ProgressResult(self.stream, self.descriptions, self.verbosity, self._total)


def _count_tests(suite: unittest.TestSuite) -> int:
    """递归统计套件中的测试数量（含嵌套 suite）。"""
    total = 0
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            total += _count_tests(item)
        else:
            total += 1
    return total


def _print_skip_summary(skipped) -> None:
    """汇总跳过原因，避免同一原因重复刷屏。"""
    if not skipped:
        return
    reasons: dict[str, int] = {}
    for _test, reason in skipped:
        reasons[reason] = reasons.get(reason, 0) + 1
    print(f"[skip] {len(skipped)} test(s) skipped:")
    for reason, count in sorted(reasons.items(), key=lambda item: (-item[1], item[0])):
        print(f"  - {reason} ({count})")


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the E2E Python contract suite with a compact summary and progress bar."
    )
    parser.add_argument(
        "--tests-dir", type=Path, default=E2E_ROOT / "tests",
        help="test directory; defaults to this project's tests/",
    )
    parser.add_argument("--pattern", default="test_*.py", help="test file name pattern")
    parser.add_argument("-v", "--verbose", action="store_true", help="print each test name")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    suite = unittest.TestLoader().discover(
        start_dir=str(args.tests_dir), pattern=args.pattern
    )
    total = _count_tests(suite)
    runner = _Runner(stream=sys.stdout, verbosity=2 if args.verbose else 0, total=total)
    result = runner.run(suite)
    _print_skip_summary(result.skipped)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
