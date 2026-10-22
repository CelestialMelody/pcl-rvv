#!/usr/bin/env python3
"""把现有板卡正确性报告显示为逐帧结果；不重新运行或修改证据。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

# This script is also run directly (board_result), where only scripts/ is on
# sys.path; the shared console helper lives in the package at the e2e root.
E2E_ROOT = Path(__file__).resolve().parents[1]
if str(E2E_ROOT) not in sys.path:
    sys.path.insert(0, str(E2E_ROOT))


def summarize(report_path: Path) -> tuple[list[tuple[str, bool, str]], str]:
    if not report_path.is_file():
        raise ValueError(f"找不到正确性报告: {report_path}")
    rows: list[tuple[str, bool, str]] = []
    app_id = ""
    seen: set[tuple[str, str, str]] = set()
    with report_path.open(encoding="utf-8") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
                identity = (record["dataset_id"], record["case"], record["frame_id"])
                if identity in seen:
                    raise ValueError(f"重复帧: {identity[2]}")
                seen.add(identity)
                current_app = record["app_id"]
                if app_id and current_app != app_id:
                    raise ValueError("报告混入多个应用")
                app_id = current_app
                comparison = record.get("comparison")
                gates = comparison.get("gates", []) if isinstance(comparison, dict) else []
                failed_gates = [str(gate.get("name", "unknown")) for gate in gates
                                if gate.get("pass") is not True]
                sides = (record["baseline"], record["candidate"])
                passed = (record["execution_pass"] is True and
                          record["parse_pass"] is True and
                          record["correctness_pass"] is True and
                          comparison is not None and
                          comparison.get("correctness_pass") is True and
                          all(side["exit_code"] == side["cause_exit_code"] == 0 and
                              side["timed_out"] is False for side in sides) and
                          not failed_gates)
                reason = ", ".join(failed_gates)
                if not passed and not reason:
                    failure = record.get("failure")
                    reason = str(failure.get("message", failure.get("category", "执行或解析失败"))) \
                        if isinstance(failure, dict) else "执行、解析或比较失败"
                rows.append((str(identity[2]), passed, reason))
            except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
                raise ValueError(f"报告第 {line_number} 行无法解读: {error}") from error
    if not rows:
        raise ValueError("正确性报告没有帧记录")
    return rows, app_id


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="显示已有板卡正确性报告")
    parser.add_argument("report", type=Path, help="correctness-report.jsonl 文件路径")
    args = parser.parse_args(argv)
    try:
        rows, app_id = summarize(args.report)
    except (OSError, ValueError) as error:
        print(f"[FAIL] {error}", file=sys.stderr)
        return 2
    from runner.console_output import display_path, emit_step
    passed_count = sum(passed for _, passed, _ in rows)
    marker = "[OK]" if passed_count == len(rows) else "[FAIL]"
    for frame_id, passed, reason in rows:
        emit_step("[OK]" if passed else "[FAIL]", "frame", frame_id, detail=reason or None)
    emit_step(marker, "compare", app_id,
              detail=f"{passed_count}/{len(rows)} frames passed; "
                     f"report={display_path(args.report)}")
    return 0 if passed_count == len(rows) else 2


if __name__ == "__main__":
    raise SystemExit(main())
