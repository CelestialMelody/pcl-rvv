"""板卡配对测量只使用现有部署，保存每次输出并按帧汇总。"""

from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from board_benchmark import _stream_benchmark, analyze  # noqa: E402


class BoardBenchmarkTests(unittest.TestCase):
    def test_local_runner_and_summary_keep_pair_order(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "args").mkdir()
            (root / "args/frame-0000.args").write_bytes(
                b"--dataset-id\0synthetic\0--frame-id\0frame-0000\0"
                + b"--source-sha256\0" + b"a" * 64 + b"\0")
            (root / "order.tsv").write_text(
                "dataset_id\tcase\tframe_id\tpair_index\tsequence_index\tside\trun_id\targs_file\n"
                "synthetic\tsmoke\tframe-0000\t0\t0\tbaseline\tleft\targs/frame-0000.args\n"
                "synthetic\tsmoke\tframe-0000\t0\t1\tcandidate\tright\targs/frame-0000.args\n",
                encoding="utf-8")
            for side, milliseconds in (("baseline", 2.0), ("candidate", 1.0)):
                binary = root / f"bin/{side}/app"
                binary.parent.mkdir(parents=True)
                binary.write_text(
                    "#!/usr/bin/env python3\n"
                    "import json\n"
                    f"print(json.dumps({{'dataset_id':'synthetic','frame_id':'frame-0000',"
                    f"'source_sha256':'{'a' * 64}',"
                    f"'status':'success','full_e2e_ms':{milliseconds},"
                    "'compute_only_ms':0.5}))\n", encoding="utf-8")
                binary.chmod(0o755)
                (root / f"lib/{side}").mkdir(parents=True)
            completed = subprocess.run([
                "bash", str(ROOT / "scripts/run_board_benchmark.sh"),
                "--order-table", "order.tsv", "--output-root", "output",
                "--collection-id", "bench-1", "--baseline-binary", "bin/baseline/app",
                "--candidate-binary", "bin/candidate/app",
                "--baseline-library-path", "lib/baseline",
                "--candidate-library-path", "lib/candidate",
                "--cpu-list", "", "--pairs", "2", "--warmups", "1",
            ], cwd=root, capture_output=True, text=True, check=False)
            stderr_path = root / "output/bench-1/runs/frame-0000-warmup-1-baseline/stderr.log"
            detail = stderr_path.read_text() if stderr_path.exists() else ""
            self.assertEqual(completed.returncode, 0, completed.stderr + detail)
            report, summary = analyze(root / "output/bench-1", root,
                                      "lidar_ground_cluster", 2)
            self.assertIn("2.000x", report)
            self.assertEqual(summary["frames"][0]["direction"], "FASTER")
            self.assertEqual(len((root / "output/bench-1/run-status.tsv").read_text().splitlines()), 7)
            status = root / "output/bench-1/run-status.tsv"
            status.write_text("\n".join(status.read_text().splitlines()[:-1]) + "\n",
                              encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "missing baseline/RVV pair 2"):
                analyze(root / "output/bench-1", root, "lidar_ground_cluster", 2)

    def test_make_uses_one_default_benchmark_id(self) -> None:
        completed = subprocess.run([
            "make", "--no-print-directory", "-n", "board_benchmark",
            "APP_ID=lidar_ground_cluster", "BOARD_DEPLOYMENT_ID=phase9-ground-test",
        ], cwd=ROOT, capture_output=True, text=True, check=False)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        ids = re.findall(r"benchmark-\d{8}T\d+", completed.stdout)
        self.assertGreaterEqual(len(ids), 3)
        self.assertEqual(len(set(ids)), 1)

    def test_per_pair_output_becomes_one_line_per_frame(self) -> None:
        """六十行 [RUN k/10] 不能淹没下面的报告。"""

        import contextlib
        import io

        script = "\n".join([
            'echo "[FRAME] frame-0000: 3 warmups, 3 paired runs"',
            'for i in 1 2 3; do echo "[RUN $i/3] frame-0000 baseline -> candidate"; done',
            'echo "[FRAME] frame-0001: 3 warmups, 3 paired runs"',
            'for i in 1 2 3; do echo "[RUN $i/3] frame-0001 candidate -> baseline"; done',
            'echo "[PASS] 2 frames measured; raw output: output/bench-1"',
            "",
        ])
        captured = io.StringIO()
        # Pin the mode: with a real terminal attached the filter keeps per-frame
        # lines out (the bar covers them), so the log contract must be asserted
        # explicitly rather than inherited from the ambient TTY.
        with contextlib.redirect_stdout(captured), mock.patch.dict(
                "os.environ", {"PCL_E2E_PROGRESS": "never", "PCL_E2E_COLOR": "never"},
                clear=False):
            returncode = _stream_benchmark(
                ["bash", "-c"], "bash -s", "", script, frames=2, pairs=3,
                progress_stream=io.StringIO())
        self.assertEqual(returncode, 0)
        output = captured.getvalue()
        self.assertNotIn("[RUN", output)
        self.assertNotIn("[FRAME]", output)
        self.assertIn("[OK]   board   frame-0000: 3 pairs", output)
        self.assertIn("[OK]   board   frame-0001: 3 pairs", output)
        self.assertIn("[OK]   board   2 frames, 6 pairs measured", output)

    def test_a_failing_remote_run_reports_failure_and_keeps_other_output(self) -> None:
        import contextlib
        import io

        script = '\n'.join([
            'echo "[FRAME] frame-0000: 0 warmups, 1 paired runs"',
            'echo "[RUN 1/1] frame-0000 baseline -> candidate"',
            'echo "[FAIL] frame-0000-pair-1 exit=7" >&2',
            "exit 5",
            "",
        ])
        captured, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(errors), \
                mock.patch.dict("os.environ", {"PCL_E2E_PROGRESS": "never"}, clear=False):
            returncode = _stream_benchmark(
                ["bash", "-c"], "bash -s", "", script, frames=1, pairs=1,
                progress_stream=io.StringIO())
        self.assertEqual(returncode, 5)
        self.assertIn("[FAIL] frame-0000-pair-1 exit=7", captured.getvalue())
        self.assertNotIn("frames measured", captured.getvalue())

    def test_report_is_english_by_default_and_has_a_chinese_variant(self) -> None:
        """报告默认英文；中文版由同一份数据渲染，措辞集中在一处。"""

        import board_benchmark as module

        frames = [{"frame_id": "frame-0000", "baseline_median_ms": 12.545,
                   "rvv_median_ms": 12.534, "speedup": 1.001,
                   "pair_speedups": [0.974, 1.045], "direction": "MIXED",
                   "components": {}}]
        english = module._render_report(app_id="lidar_ground_cluster", frames=frames,
                                        details=[], pairs=10, warmups=3, lang="en")
        chinese = module._render_report(app_id="lidar_ground_cluster", frames=frames,
                                        details=[], pairs=10, warmups=3, lang="zh")
        for expected in ("Context", "Per-frame", "Note", "board paired measurement"):
            self.assertIn(expected, english)
        self.assertNotIn("板卡配对测量", english)
        for expected in ("上下文", "逐帧结果", "说明"):
            self.assertIn(expected, chinese)
        # Both variants must agree on the numbers.
        self.assertIn("12.545", english)
        self.assertIn("12.545", chinese)

    def test_report_layout_matches_the_workbench_shape(self) -> None:
        import board_benchmark as module

        frames = [{"frame_id": "frame-0000", "baseline_median_ms": 12.5,
                   "rvv_median_ms": 12.4, "speedup": 1.008,
                   "pair_speedups": [1.0, 1.02], "direction": "FASTER",
                   "components": {}}]
        text = module._render_report(app_id="app", frames=frames, details=[],
                                     pairs=10, warmups=3, lang="en")
        lines = text.splitlines()
        self.assertEqual(lines[0], "=" * 78)
        self.assertEqual(lines[0], lines[2])
        self.assertIn(" | ", text)
        self.assertIn("-+-", text)
        self.assertTrue(text.endswith("\n"))

    def test_report_colour_never_reaches_the_saved_file(self) -> None:
        import re

        import board_benchmark as module

        frames = [{"frame_id": "frame-0000", "baseline_median_ms": 12.5,
                   "rvv_median_ms": 12.4, "speedup": 1.008,
                   "pair_speedups": [1.0, 1.02], "direction": "FASTER",
                   "components": {}}]
        arguments = dict(app_id="app", frames=frames, details=[], pairs=10, warmups=3,
                         lang="en")
        plain = module._render_report(color=False, **arguments)
        coloured = module._render_report(color=True, **arguments)
        self.assertNotIn("\x1b[", plain)
        self.assertIn("\x1b[", coloured)
        # Stripping colour must reproduce the artifact byte for byte.
        self.assertEqual(re.sub(r"\x1b\[[0-9;]*m", "", coloured), plain)

    def test_report_notes_come_from_the_note_files(self) -> None:
        """报告里的说明句来自 notes 文件，代码里不写 prose。"""

        import board_benchmark as module
        from runner.report_notes import read_notes_for_language

        root = Path(__file__).resolve().parents[1]
        frames = [{"frame_id": "frame-0000", "baseline_median_ms": 12.5,
                   "rvv_median_ms": 12.4, "speedup": 1.008,
                   "pair_speedups": [1.0, 1.02], "direction": "FASTER",
                   "components": {}}]
        notes = read_notes_for_language(root / "config", lang="en", role="board",
                                        values={"pairs": 10, "warmups": 3})
        self.assertTrue(notes)
        text = module._render_report(app_id="app", frames=frames, details=[],
                                     pairs=10, warmups=3, lang="en", notes=notes)
        for note in notes:
            self.assertIn(note.split(".")[0][:40], text)

    def test_no_notes_means_no_note_lines(self) -> None:
        import board_benchmark as module

        frames = [{"frame_id": "frame-0000", "baseline_median_ms": 1.0,
                   "rvv_median_ms": 1.0, "speedup": 1.0,
                   "pair_speedups": [1.0], "direction": "MIXED", "components": {}}]
        text = module._render_report(app_id="app", frames=frames, details=[],
                                     pairs=1, warmups=0, lang="en", notes=[])
        self.assertNotIn("  • ", text)


if __name__ == "__main__":
    unittest.main()
