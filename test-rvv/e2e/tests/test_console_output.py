"""交互终端进度与机器输出分离合同。"""

from __future__ import annotations

from io import StringIO
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock


class ConsoleOutputContracts(unittest.TestCase):
    def test_progress_uses_thin_track_and_keeps_machine_stdout_clean(self) -> None:
        """把进度写到 stdout 或退化成粗方块时必须失败。"""

        from runner.console_output import format_progress

        rendered = format_progress(
            label="baseline: build/install PCL", completed=3, total=10,
            elapsed_seconds=12.4, width=12, terminal_width=72,
            activity="Building")
        self.assertTrue(rendered.startswith("Building  [==>"), rendered)
        self.assertIn("3/10", rendered)
        self.assertIn("[==>", rendered)
        self.assertNotIn("╺", rendered)
        self.assertNotIn("━", rendered)
        self.assertNotIn("─", rendered)
        self.assertNotIn("█", rendered)
        self.assertNotIn("\n", rendered)

    def test_progress_right_aligns_elapsed_time_and_middle_truncates_label(self) -> None:
        from runner.console_output import format_progress

        rendered = format_progress(
            label="baseline/lidar_ground_cluster: compile application 4/6",
            completed=105, total=206, elapsed_seconds=126.0,
            width=20, terminal_width=52, activity="Building")
        self.assertTrue(rendered.endswith("02:06"), rendered)
        self.assertIn("…", rendered)
        self.assertLessEqual(len(rendered), 52)

    def test_reusable_terminal_progress_module_has_no_project_imports(self) -> None:
        from runner import terminal_progress

        source = Path(terminal_progress.__file__).read_text(encoding="utf-8")
        self.assertNotIn("from scripts", source)
        self.assertNotIn("from runner.app", source)
        self.assertIn("can be copied", source)

    def test_human_success_is_short_but_machine_mode_remains_json(self) -> None:
        """交互摘要变长或非交互输出不再是 JSON 时必须失败。"""

        from runner.console_output import emit_success

        human_stream = StringIO()
        emit_success(
            {"status": "ok", "profiles": 5},
            human_message="build configuration verified (5 profiles)",
            stream=human_stream, human=True)
        self.assertEqual(
            human_stream.getvalue(),
            "[OK]   build configuration verified (5 profiles)\n")

        machine_stream = StringIO()
        emit_success(
            {"status": "ok", "profiles": 5},
            human_message="ignored", stream=machine_stream, human=False)
        self.assertEqual(machine_stream.getvalue(), '{"profiles": 5, "status": "ok"}\n')

    def test_build_command_progress_does_not_replace_build_log(self) -> None:
        """实时进度不能吞掉后续诊断需要的完整构建日志。"""

        from scripts.build_support import run

        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "build.log"
            progress = StringIO()
            with mock.patch.dict(
                    "os.environ", {"PCL_E2E_PROGRESS": "always"}, clear=False), \
                    mock.patch("runner.console_output.sys.stderr", progress):
                run(
                    ["sh", "-c", "printf '[1/2] compile\\n[2/2] link\\n'"],
                    log=log, progress_label="baseline: build/install PCL")
            self.assertEqual(log.read_text(encoding="utf-8"),
                             "[1/2] compile\n[2/2] link\n")
            self.assertIn("2/2", progress.getvalue())
            self.assertNotIn("█", progress.getvalue())

    def test_python_suite_uses_the_same_progress_visual_language(self) -> None:
        """测试套件重新引入井号条或另一套边框时必须失败。"""

        from scripts.run_python_tests import _progress_line

        rendered = _progress_line(
            completed=3, total=10, name="fixture.test", width=80,
            elapsed_seconds=4.0)
        self.assertTrue(rendered.startswith("Testing  [=====>"), rendered)
        self.assertIn("[=====>", rendered)
        self.assertNotIn("╺", rendered)
        self.assertNotIn("━", rendered)
        self.assertNotIn("─", rendered)
        self.assertNotIn("#", rendered)
        self.assertNotIn("█", rendered)

    def test_python_suite_colors_completed_and_remaining_segments_on_tty(self) -> None:
        from runner.terminal_progress import ANSI_DIM, ANSI_GREEN
        from scripts.run_python_tests import _progress_line

        rendered = _progress_line(
            completed=3, total=10, name="fixture.test", width=80,
            elapsed_seconds=4.0, color=True)
        self.assertIn(ANSI_GREEN, rendered)
        self.assertIn(ANSI_DIM, rendered)

    def test_explicit_project_color_mode_overrides_no_color(self) -> None:
        from runner.terminal_progress import color_enabled

        stream = mock.Mock()
        stream.isatty.return_value = True
        with mock.patch.dict(
                "os.environ",
                {"NO_COLOR": "1", "PCL_E2E_COLOR": "always"}, clear=False):
            self.assertTrue(color_enabled(stream))
        with mock.patch.dict(
                "os.environ", {"PCL_E2E_COLOR": "never"}, clear=False):
            self.assertFalse(color_enabled(stream))

    def test_dumb_terminal_uses_no_color_fallback(self) -> None:
        from runner.terminal_progress import color_enabled

        stream = mock.Mock()
        stream.isatty.return_value = True
        with mock.patch.dict(
                "os.environ",
                {"TERM": "dumb", "PCL_E2E_COLOR": "auto"}, clear=True):
            self.assertFalse(color_enabled(stream))

    def test_board_stage_marker_is_not_presented_as_progress(self) -> None:
        """Workflow stages locate work but do not claim within-stage completion.

        The marker must therefore not look like the remote benchmark's
        ``[RUN k/N]`` line, which *is* within-frame progress.
        """

        from runner.console_output import ProgressDisplay, format_stage

        rendered = format_stage(step=2, total=5, label="Prepare and deploy")
        self.assertEqual(rendered, "[RUN]  Prepare and deploy  (2/5)")
        self.assertNotIn("⟦", rendered)
        self.assertFalse(ProgressDisplay("stage").observe(rendered))

    def test_unknown_work_uses_spinner_instead_of_fake_progress_track(self) -> None:
        from runner.console_output import format_progress

        rendered = format_progress(
            label="baseline: configure PCL", completed=None, total=None,
            elapsed_seconds=12.4, pulse=3, activity="Configuring")
        self.assertTrue(rendered.startswith("⠸ Configuring"), rendered)
        self.assertNotIn("working", rendered)
        self.assertIn("baseline: configure PCL", rendered)
        self.assertNotIn("⟦", rendered)

    def test_unknown_work_finishes_as_a_stable_success_line(self) -> None:
        from runner.console_output import ProgressDisplay

        progress = StringIO()
        with mock.patch.dict(
                "os.environ", {"PCL_E2E_PROGRESS": "always"}, clear=False), \
                mock.patch("runner.console_output.time.monotonic",
                           side_effect=(10.0, 12.0)):
            display = ProgressDisplay("baseline: configure PCL", stream=progress,
                                      phase="build")
            display.finish(success=True)
        self.assertTrue(
            progress.getvalue().endswith(
                "[OK]   build   baseline: configure PCL (00:02)\n"),
            progress.getvalue())

    def test_narrow_progress_keeps_activity_count_and_time(self) -> None:
        from runner.console_output import format_progress

        rendered = format_progress(
            label="very/long/path/to/a/current/test/name",
            completed=36, total=301, elapsed_seconds=23,
            width=20, terminal_width=32, activity="Testing")
        self.assertTrue(rendered.startswith("Testing"), rendered)
        self.assertIn("[36/301]", rendered)
        self.assertTrue(rendered.endswith("00:23"), rendered)
        self.assertLessEqual(len(rendered), 32)

    def test_progress_reader_fails_closed_on_invalid_text_output(self) -> None:
        """输出解码失败不能让主线程永久等待 reader sentinel。"""

        from scripts.build_support import BuildContractError, run

        progress = StringIO()
        with mock.patch.dict(
                "os.environ", {"PCL_E2E_PROGRESS": "always"}, clear=False), \
                mock.patch("runner.console_output.sys.stderr", progress), \
                self.assertRaisesRegex(BuildContractError, "progress output"):
            run(
                [sys.executable, "-c", "import os; os.write(1, b'\\xff')"],
                progress_label="invalid-output")

    def test_logged_progress_preserves_full_output_without_terminal_noise(self) -> None:
        script = Path(__file__).resolve().parents[1] / "scripts/run_logged_progress.py"
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "command.log"
            result = __import__("subprocess").run(
                [sys.executable, str(script), "--phase", "build",
                 "--label", "compile contracts",
                 "--log", str(log), "--success-message", "contracts compiled",
                 "--", sys.executable, "-c",
                 "print('full compiler command'); print('diagnostic detail')"],
                text=True, capture_output=True, check=False,
                env={**__import__("os").environ,
                     "PCL_E2E_OUTPUT_FORMAT": "human", "PCL_E2E_COLOR": "never"})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("[OK]   build   contracts compiled", result.stdout)
            self.assertNotIn(str(log), result.stdout)
            self.assertNotIn("full compiler command", result.stdout)
            logged = log.read_text(encoding="utf-8")
            self.assertTrue(logged.startswith("$ "), logged)
            self.assertIn("full compiler command\ndiagnostic detail\n", logged)

            second = __import__("subprocess").run(
                [sys.executable, str(script), "--label", "compile contracts",
                 "--log", str(log), "--", sys.executable, "-c", "print('new')"],
                text=True, capture_output=True, check=False)
            self.assertEqual(second.returncode, 2)
            self.assertIn("refusing to overwrite", second.stderr)


class OutputGrammarContracts(unittest.TestCase):
    """输出语汇与 pcl-rvv-workbench 的 console-output 合同对齐。"""

    def test_remote_pair_lines_are_progress_not_results(self) -> None:
        from runner.console_output import ProgressDisplay

        progress = StringIO()
        with mock.patch.dict(
                "os.environ", {"PCL_E2E_PROGRESS": "always"}, clear=False):
            display = ProgressDisplay("frame-0002", stream=progress)
            display.set_total(50)
            consumed = display.observe("[RUN 3/10] frame-0002 baseline -> candidate")
        self.assertTrue(consumed)
        self.assertEqual((display.completed, display.total), (3, 10))
        self.assertIn("\r", progress.getvalue())

    def test_a_plain_log_line_is_not_consumed(self) -> None:
        from runner.console_output import ProgressDisplay

        display = ProgressDisplay("frame", stream=StringIO())
        self.assertFalse(display.observe("baseline compile 3/6"))

    def test_human_output_is_the_default_for_a_redirected_stream(self) -> None:
        """保存下来的运行日志是给人看的；JSON 要显式开启。"""

        from runner.console_output import human_output_enabled

        stream = StringIO()
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertTrue(human_output_enabled(stream))
        with mock.patch.dict("os.environ", {"PCL_E2E_OUTPUT_FORMAT": "json"}, clear=True):
            self.assertFalse(human_output_enabled(stream))
        with mock.patch.dict("os.environ", {"PCL_E2E_OUTPUT_FORMAT": "never"}, clear=True):
            self.assertFalse(human_output_enabled(stream))

    def test_display_path_is_relative_below_cwd_and_short_outside(self) -> None:
        from runner.console_output import display_path

        inside = Path.cwd() / "tmp" / "e2e" / "runs" / "r" / "report.txt"
        self.assertEqual(display_path(inside), "tmp/e2e/runs/r/report.txt")
        outside = "/somewhere/else/entirely/report.txt"
        rendered = display_path(outside)
        self.assertTrue(rendered.startswith("…"), rendered)
        self.assertTrue(rendered.endswith("report.txt"), rendered)


class SharedProgressContracts(unittest.TestCase):
    """一个编译循环共用一条进度线，而不是每个编译单元打一行。"""

    def test_a_shared_display_is_finished_by_the_caller(self) -> None:
        from runner.console_output import ProgressDisplay
        from scripts.build_support import run

        progress = StringIO()
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.dict("os.environ", {"PCL_E2E_PROGRESS": "always"},
                                clear=False):
            display = ProgressDisplay("compile", stream=progress)
            display.set_total(2)
            for index in range(2):
                run([sys.executable, "-c", "print('tu')"],
                    log=Path(directory) / f"compile-{index}.log", progress=display)
            # run() must not close a display it does not own.
            self.assertNotIn("[OK]", progress.getvalue())
            display.finish(success=True)
        self.assertIn("[OK]", progress.getvalue())

    def test_a_shared_display_stays_open_after_a_failed_command(self) -> None:
        from runner.console_output import ProgressDisplay
        from scripts.build_support import ExternalCommandError, run

        progress = StringIO()
        with mock.patch.dict("os.environ", {"PCL_E2E_PROGRESS": "always"},
                             clear=False):
            display = ProgressDisplay("compile", stream=progress)
            with self.assertRaises(ExternalCommandError):
                run([sys.executable, "-c", "raise SystemExit(3)"], progress=display)
            self.assertNotIn("[OK]", progress.getvalue())
            display.finish(success=False)
        self.assertIn("[FAIL]", progress.getvalue())


class TrackShapeContracts(unittest.TestCase):
    """进度轨道形状不随颜色变化：终端截图与保存日志必须一致。"""

    def test_colour_never_changes_the_visible_track(self) -> None:
        import re

        from runner.terminal_progress import format_progress

        arguments = dict(label="frame-0002", completed=3, total=10, elapsed_seconds=12,
                         width=20, terminal_width=72, activity="Measuring")
        plain = format_progress(color=False, **arguments)
        coloured = format_progress(color=True, **arguments)
        self.assertIn("[=====>", plain)
        self.assertEqual(re.sub(r"\x1b\[[0-9;]*m", "", coloured), plain)

    def test_the_track_is_ascii_at_every_ratio(self) -> None:
        from runner.terminal_progress import format_progress

        for completed, total, expected in ((0, 10, "["), (5, 10, "=>"), (10, 10, "==")):
            rendered = format_progress(
                label="x", completed=completed, total=total, elapsed_seconds=0,
                width=12, terminal_width=80, color=False)
            self.assertIn(expected, rendered, rendered)
            for glyph in "╺━─█":
                self.assertNotIn(glyph, rendered)

    def test_status_marker_is_the_only_coloured_part(self) -> None:
        import re

        from runner.console_output import format_status

        coloured = format_status("[OK]", "frame", "frame-0000",
                                 detail="2 pairs", color=True)
        plain = format_status("[OK]", "frame", "frame-0000", detail="2 pairs")
        self.assertEqual(re.sub(r"\x1b\[[0-9;]*m", "", coloured), plain)
        # Exactly one tinted span, and it covers the marker only.
        self.assertEqual(len(re.findall(r"\x1b\[", coloured)), 2)
        self.assertTrue(coloured.startswith("\x1b["))

    def test_no_colour_variable_wins_over_a_terminal(self) -> None:
        import io

        from runner.console_output import color_enabled

        class Tty(io.StringIO):
            def isatty(self):
                return True

        with mock.patch.dict("os.environ", {"NO_COLOR": "1", "PCL_E2E_COLOR": "auto"},
                             clear=False):
            self.assertFalse(color_enabled(Tty()))
        with mock.patch.dict("os.environ", {"PCL_E2E_COLOR": "always"}, clear=False):
            self.assertTrue(color_enabled(io.StringIO()))

    def test_a_logged_step_prints_one_line_in_each_mode(self) -> None:
        """终端与日志都只出一行：不能既 finish 又 emit_step。"""

        script = Path(__file__).resolve().parents[1] / "scripts/run_logged_progress.py"
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "step.log"
            piped = __import__("subprocess").run(
                [sys.executable, str(script), "--phase", "deploy", "--label", "runtime tree",
                 "--log", str(log), "--success-message", "runtime tree ready",
                 "--", sys.executable, "-c", "print('detail')"],
                text=True, capture_output=True, check=False,
                env={**__import__("os").environ,
                     "PCL_E2E_OUTPUT_FORMAT": "human", "PCL_E2E_PROGRESS": "never",
                     "PCL_E2E_COLOR": "never"})
        self.assertEqual(piped.returncode, 0, piped.stderr)
        lines = [line for line in piped.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, piped.stdout)
        self.assertEqual(lines[0], "[OK]   deploy  runtime tree ready")


if __name__ == "__main__":
    unittest.main()
