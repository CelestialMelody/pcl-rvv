"""板卡正确性报告的终端摘要只消费报告本身，不重跑应用。"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from show_board_result import summarize  # noqa: E402


class BoardResultSummaryTests(unittest.TestCase):
    def test_pass_and_failed_business_gate(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "correctness-report.jsonl"
            def row(frame: str, *, passed: bool) -> dict:
                side = {"exit_code": 0, "cause_exit_code": 0, "timed_out": False}
                return {
                    "app_id": "scan_odometry", "dataset_id": "synthetic",
                    "case": "provided", "frame_id": frame,
                    "baseline": side, "candidate": side,
                    "execution_pass": True, "parse_pass": True,
                    "correctness_pass": passed, "failure": None,
                    "comparison": {"correctness_pass": passed,
                                   "gates": [{"name": "pose", "pass": passed}]},
                }
            report.write_text("".join(json.dumps(item) + "\n" for item in (
                row("pair-000000", passed=True), row("pair-000001", passed=False))),
                encoding="utf-8")
            rows, app_id = summarize(report)
        self.assertEqual(app_id, "scan_odometry")
        self.assertEqual(rows, [("pair-000000", True, ""),
                                ("pair-000001", False, "pose")])

    def test_empty_report_fails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "correctness-report.jsonl"
            report.write_text("", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "没有帧记录"):
                summarize(report)


if __name__ == "__main__":
    unittest.main()
