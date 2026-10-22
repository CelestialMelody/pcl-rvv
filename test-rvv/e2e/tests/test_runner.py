"""运行编排、配对统计和 Evidence Doctor 合同测试。

测试使用临时可执行脚本验证真实 subprocess（子进程）边界；只有超时、
Doctor 输出损坏等外部进程行为通过测试脚本注入。统计夹具保留全部 20 个
相邻 A/B 配对，不用删值后的理想化输入替代正式合同。
"""

from __future__ import annotations

from dataclasses import replace
import io
import json
import math
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch


E2E_ROOT = Path(__file__).resolve().parents[1]
if str(E2E_ROOT) not in sys.path:
    sys.path.insert(0, str(E2E_ROOT))
TEST_ROOT = Path(__file__).resolve().parent
if str(TEST_ROOT) not in sys.path:
    sys.path.insert(0, str(TEST_ROOT))

from runner.execute import RunnerContractError, run_case
from runner.models import RunMode
from runner.config import resolve_experiment
from test_correctness import record_payload


EXPERIMENT = E2E_ROOT / "apps/lidar_ground_cluster/config/experiments/synthetic-smoke.yaml"
BASELINE = E2E_ROOT / "config/builds/baseline.yaml"


def _resolved():
    return resolve_experiment(EXPERIMENT, BASELINE, None)


def _write_executable(path: Path, body: str) -> Path:
    path.write_text("#!/usr/bin/env python3\n" + textwrap.dedent(body), encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _write_full_record_executable(path: Path) -> Path:
    correctness = record_payload()
    payload = repr(correctness)
    return _write_executable(path, f"""
        import json, sys
        args = dict(zip(sys.argv[1::2], sys.argv[2::2]))
        payload = {payload}
        payload["dataset_id"] = args["--dataset-id"]
        payload["frame_id"] = args["--frame-id"]
        payload["source_sha256"] = args["--source-sha256"]
        print(json.dumps(payload, sort_keys=True))
    """)




class ExecuteTests(unittest.TestCase):
    def _prepare_manifest(self, root: Path, frame_count: int = 2):
        dataset_root = root / "dataset"
        frames = dataset_root / "frames"
        truth = dataset_root / "truth"
        frames.mkdir(parents=True)
        truth.mkdir()
        manifest_rows = []
        for index in range(frame_count):
            pcd = frames / f"frame-{index:04d}.pcd"
            truth_path = truth / f"frame-{index:04d}.truth.json"
            pcd.write_bytes(b"pcd")
            truth_path.write_text("{}\n", encoding="utf-8")
            manifest_rows.append({
                "frame_id": f"frame-{index:04d}",
                "pcd": f"frames/{pcd.name}",
                "truth": f"truth/{truth_path.name}",
                "source_sha256": f"{index + 1:064x}",
            })
        manifest = dataset_root / "frame_manifest.json"
        manifest.write_text(json.dumps({
            "schema_version": 1,
            "dataset_id": "synthetic-v1",
            "frame_count": frame_count,
            "input_manifest_sha256": "f" * 64,
            "frames": manifest_rows,
        }) + "\n", encoding="utf-8")
        resolved = _resolved()
        dataset = dict(resolved.dataset)
        dataset["frame_manifest"] = str(manifest)
        dataset["input_manifest_sha256"] = "f" * 64
        return replace(resolved, dataset=dataset, input_manifest_sha256="f" * 64)

    def test_runs_frames_in_manifest_order_and_freezes_cpp_argv(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            resolved = self._prepare_manifest(root)
            executable = _write_full_record_executable(root / "capture.py")
            env_name = resolved.build["expected_binary_env_var"]
            with patch.dict(os.environ, {env_name: str(executable)}):
                record = run_case(
                    resolved, executable, RunMode.LOCAL,
                    run_root=root / "runs", invocation_id="order-test",
                )
            self.assertEqual([frame.frame_id for frame in record.frames],
                             ["frame-0000", "frame-0001"])
            argv = record.frames[0].argv
            self.assertEqual(argv[0], str(executable.resolve()))
            self.assertEqual(argv[argv.index("--leaf-size") + 1], "0.2")
            self.assertEqual(argv[argv.index("--sac-seed-policy") + 1],
                             "pcl_fixed_12345")
            self.assertEqual(argv[argv.index("--timing-mode") + 1], "correctness")
            self.assertNotIn(".yaml", " ".join(argv))

    def test_rejects_performance_timing_mode_before_creating_run(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            resolved = self._prepare_manifest(root, frame_count=1)
            executable = _write_full_record_executable(root / "capture.py")
            env_name = resolved.build["expected_binary_env_var"]
            with patch.dict(os.environ, {env_name: str(executable)}), \
                    self.assertRaisesRegex(RunnerContractError, "timing_mode"):
                run_case(
                    resolved, executable, RunMode.LOCAL, timing_mode="performance",
                    run_root=root / "runs", invocation_id="invalid-mode",
                )
            self.assertFalse((root / "runs").exists())

    def test_timeout_and_process_failure_are_retained(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            resolved = self._prepare_manifest(root, frame_count=1)
            scripts = (
                ("timeout.py", "import time\ntime.sleep(1)\n", "timeout", True),
                ("failure.py", "import sys\nprint('boom', file=sys.stderr)\nsys.exit(7)\n",
                 "execution", False),
            )
            for number, (name, body, category, timed_out) in enumerate(scripts):
                executable = _write_executable(root / name, body)
                env_name = resolved.build["expected_binary_env_var"]
                with self.subTest(name=name), patch.dict(
                    os.environ, {env_name: str(executable)}
                ):
                    record = run_case(
                        resolved, executable, RunMode.LOCAL,
                        run_root=root / f"runs-{number}",
                        invocation_id=f"failure-{number}", timeout_seconds=0.02,
                    )
                    frame = record.frames[0]
                    self.assertFalse(record.success)
                    self.assertEqual(frame.failure_category, category)
                    self.assertEqual(frame.timed_out, timed_out)
                    self.assertIsNotNone(frame.started_at_utc)
                    self.assertIsNotNone(frame.finished_at_utc)
                    self.assertTrue((Path(record.run_directory) / "run-record.json").is_file())

    def test_identity_only_json_is_retained_as_parse_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            resolved = self._prepare_manifest(root, frame_count=1)
            executable = _write_executable(root / "incomplete.py", """
                import json, sys
                args = dict(zip(sys.argv[1::2], sys.argv[2::2]))
                print(json.dumps({
                    "dataset_id": args["--dataset-id"],
                    "frame_id": args["--frame-id"],
                    "source_sha256": args["--source-sha256"],
                }))
            """)
            env_name = resolved.build["expected_binary_env_var"]
            with patch.dict(os.environ, {env_name: str(executable)}):
                record = run_case(
                    resolved, executable, RunMode.LOCAL,
                    run_root=root / "runs", invocation_id="strict-json",
                )
            self.assertFalse(record.success)
            self.assertEqual(record.frames[0].failure_category, "parse")
            self.assertIsNone(record.frames[0].parsed_json)

    def test_fixed_invocation_id_refuses_to_replace_existing_run(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            resolved = self._prepare_manifest(root, frame_count=1)
            executable = _write_full_record_executable(root / "ok.py")
            env_name = resolved.build["expected_binary_env_var"]
            with patch.dict(os.environ, {env_name: str(executable)}):
                run_case(resolved, executable, RunMode.LOCAL,
                         run_root=root / "runs", invocation_id="same")
                with self.assertRaises(FileExistsError):
                    run_case(resolved, executable, RunMode.LOCAL,
                             run_root=root / "runs", invocation_id="same")

    def test_missing_or_mismatched_expected_binary_is_structured_failure(self) -> None:
        resolved = _resolved()
        env_name = resolved.build["expected_binary_env_var"]
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(RunnerContractError) as missing:
                run_case(resolved, Path("/missing"), RunMode.LOCAL)
        self.assertEqual(missing.exception.category, "environment")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            left = _write_executable(root / "left.py", "print('{}')\n")
            right = _write_executable(root / "right.py", "print('{}')\n")
            with patch.dict(os.environ, {env_name: str(left)}):
                with self.assertRaises(RunnerContractError) as mismatch:
                    run_case(resolved, right, RunMode.LOCAL)
            self.assertEqual(mismatch.exception.category, "config")

    def test_qemu_without_explicit_limit_still_runs_exactly_one_frame(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            resolved = self._prepare_manifest(root)
            executable = _write_full_record_executable(root / "qemu-smoke.py")
            env_name = resolved.build["expected_binary_env_var"]
            with patch.dict(os.environ, {
                env_name: str(executable),
                "PCL_E2E_QEMU_COMMAND": "env",
            }):
                record = run_case(
                    resolved, executable, RunMode.QEMU,
                    run_root=root / "runs", invocation_id="qemu-one-frame",
                )
            self.assertEqual(record.evidence_role, "qemu_smoke_only")
            self.assertEqual(len(record.frames), 1)

    def test_qemu_prefix_failure_persists_run_record(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            resolved = self._prepare_manifest(root, frame_count=1)
            executable = _write_full_record_executable(root / "qemu.py")
            env_name = resolved.build["expected_binary_env_var"]
            with patch.dict(os.environ, {
                env_name: str(executable), "PCL_E2E_QEMU_COMMAND": "   ",
            }):
                with self.assertRaises(RunnerContractError):
                    run_case(resolved, executable, RunMode.QEMU,
                             run_root=root / "runs", invocation_id="bad-prefix")
            records = list((root / "runs").glob("*/run-record.json"))
            self.assertEqual(len(records), 1)
            payload = json.loads(records[0].read_text(encoding="utf-8"))
            self.assertFalse(payload["success"])
            self.assertEqual(payload["failure_category"], "environment")

    def test_pre_exec_argv_failure_persists_zero_frame_run_record(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            resolved = self._prepare_manifest(root, frame_count=1)
            executable = _write_full_record_executable(root / "argv.py")
            env_name = resolved.build["expected_binary_env_var"]
            injected = RunnerContractError("environment", "injected missing input")
            with patch.dict(os.environ, {env_name: str(executable)}), patch(
                "runner.execute._cpp_arguments", side_effect=injected
            ):
                with self.assertRaises(RunnerContractError):
                    run_case(resolved, executable, RunMode.LOCAL,
                             run_root=root / "runs", invocation_id="bad-argv")
            record_path = next((root / "runs").glob("*/run-record.json"))
            payload = json.loads(record_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["frames"], [])
            self.assertEqual(payload["failure_category"], "environment")

    def test_late_pre_exec_failure_retains_successful_frames(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            resolved = self._prepare_manifest(root, frame_count=2)
            executable = _write_full_record_executable(root / "late.py")
            original = executable.read_text(encoding="utf-8")
            executable.write_text(original.replace(
                "print(json.dumps(payload, sort_keys=True))",
                "\nif args['--frame-id'] == 'frame-0000':\n"
                "    from pathlib import Path\n"
                "    Path(args['--pcd']).with_name('frame-0001.pcd').unlink()\n"
                "print(json.dumps(payload, sort_keys=True))",
            ), encoding="utf-8")
            executable.chmod(executable.stat().st_mode | stat.S_IXUSR)
            env_name = resolved.build["expected_binary_env_var"]
            with patch.dict(os.environ, {env_name: str(executable)}):
                with self.assertRaises(RunnerContractError):
                    run_case(resolved, executable, RunMode.LOCAL,
                             run_root=root / "runs", invocation_id="late-input")
            record_path = next((root / "runs").glob("*/run-record.json"))
            payload = json.loads(record_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["schema_version"], 3)
            self.assertEqual(len(payload["frames"]), 1)
            self.assertEqual(payload["frames"][0]["exit_code"], 0)
            self.assertEqual(payload["frames"][0]["cause_exit_code"], 0)
            self.assertTrue(payload["frames"][0]["parsed_json"])
            self.assertEqual(payload["failure_category"], "environment")

class CliTests(unittest.TestCase):
    def _run_cli(self, arguments: list[str], env: dict[str, str]):
        if arguments and arguments[0] in {"run-one", "compare"} and "--app-id" not in arguments:
            arguments = [arguments[0], "--app-id", "lidar_ground_cluster", *arguments[1:]]
        return subprocess.run(
            [sys.executable, "-m", "runner.cli", *arguments],
            cwd=E2E_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_run_one_emits_one_machine_readable_summary(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable = _write_full_record_executable(root / "run-one.py")
            env = dict(os.environ)
            env["PYTHONPATH"] = str(E2E_ROOT)
            env["PCL_E2E_BASELINE_BINARY"] = str(executable)
            completed = self._run_cli([
                "run-one", "--experiment", str(EXPERIMENT),
                "--build", str(BASELINE), "--mode", "local",
                "--frames", "1", "--run-root", str(root / "runs"),
            ], env)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(len(completed.stdout.splitlines()), 1)
            payload = json.loads(completed.stdout)
            self.assertEqual(payload["status"], "ok")
            self.assertEqual(payload["command"], "run-one")
            self.assertEqual(payload["evidence_role"], "local_diagnostic")
            self.assertFalse(payload["performance_conclusion_allowed"])
            self.assertIsNone(payload["decision_bucket"])

    def test_compare_uses_strict_correctness_and_never_assigns_local_bucket(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable = _write_full_record_executable(root / "compare.py")
            env = dict(os.environ)
            env["PYTHONPATH"] = str(E2E_ROOT)
            env["PCL_E2E_BASELINE_BINARY"] = str(executable)
            env["PCL_E2E_RVV_BINARY"] = str(executable)
            completed = self._run_cli([
                "compare", "--experiment", str(EXPERIMENT),
                "--baseline-build", str(BASELINE),
                "--candidate-build", str(E2E_ROOT / "config/builds/rvv.yaml"),
                "--mode", "local", "--frames", "1",
                "--run-root", str(root / "runs"),
            ], env)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(len(completed.stdout.splitlines()), 1)
            payload = json.loads(completed.stdout)
            self.assertEqual(payload["status"], "ok")
            self.assertTrue(payload["correctness"][0]["correctness_pass"])
            self.assertFalse(payload["performance_conclusion_allowed"])
            self.assertIsNone(payload["decision_bucket"])
            self.assertNotIn("paired_observations", payload)
            self.assertNotIn("statistics", payload)

    def test_cli_rejects_nonfinite_timeout_as_invocation_error(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(E2E_ROOT)
        completed = self._run_cli([
            "run-one", "--experiment", str(EXPERIMENT), "--build", str(BASELINE),
            "--mode", "local", "--timeout-seconds", "nan",
        ], env)
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(json.loads(completed.stderr)["category"], "invocation")

    def test_cli_requires_app_id_for_every_formal_run(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(E2E_ROOT)
        completed = subprocess.run(
            [sys.executable, "-m", "runner.cli", "run-one",
             "--experiment", str(EXPERIMENT), "--build", str(BASELINE),
             "--mode", "local"],
            cwd=E2E_ROOT, env=env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(completed.returncode, 2)
        self.assertIn("--app-id", json.loads(completed.stderr)["message"])

    def test_cli_errors_are_single_line_json_with_stable_categories(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(E2E_ROOT)
        env.pop("PCL_E2E_BASELINE_BINARY", None)
        cases = (
            (["run-one", "--experiment", str(EXPERIMENT), "--build", str(BASELINE),
              "--mode", "local", "--frames", "1"], "environment"),
            (["compare", "--experiment", str(EXPERIMENT),
              "--baseline-build", str(BASELINE),
              "--candidate-build", str(E2E_ROOT / "config/builds/rvv.yaml"),
              "--mode", "qemu", "--frames", "2"], "invocation"),
        )
        for arguments, category in cases:
            with self.subTest(category=category):
                completed = self._run_cli(arguments, env)
                self.assertNotEqual(completed.returncode, 0)
                self.assertEqual(completed.stdout, "")
                self.assertEqual(len(completed.stderr.splitlines()), 1)
                payload = json.loads(completed.stderr)
                self.assertEqual(payload["status"], "error")
                self.assertEqual(payload["category"], category)

    def test_correctness_failure_persists_complete_report(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            baseline = _write_full_record_executable(root / "baseline.py")
            candidate = _write_full_record_executable(root / "candidate.py")
            source = candidate.read_text(encoding="utf-8")
            candidate.write_text(source.replace(
                'payload["dataset_id"] = args["--dataset-id"]',
                'payload["plane_coefficients"] = [1.0, 0.0, 0.0, 0.0]\n'
                'payload["dataset_id"] = args["--dataset-id"]',
            ), encoding="utf-8")
            candidate.chmod(candidate.stat().st_mode | stat.S_IXUSR)
            env = dict(os.environ)
            env["PYTHONPATH"] = str(E2E_ROOT)
            env["PCL_E2E_BASELINE_BINARY"] = str(baseline)
            env["PCL_E2E_RVV_BINARY"] = str(candidate)
            completed = self._run_cli([
                "compare", "--experiment", str(EXPERIMENT),
                "--baseline-build", str(BASELINE),
                "--candidate-build", str(E2E_ROOT / "config/builds/rvv.yaml"),
                "--mode", "local", "--frames", "1",
                "--run-root", str(root / "runs"),
            ], env)
            self.assertEqual(completed.returncode, 2)
            error = json.loads(completed.stderr)
            self.assertEqual(error["category"], "correctness")
            self.assertTrue(error["details"]["reports"][0]["gates"])
            reports = list((root / "runs").glob("*/correctness-report.json"))
            self.assertEqual(len(reports), 1)
            artifact = json.loads(reports[0].read_text(encoding="utf-8"))
            self.assertFalse(artifact["correctness_pass"])
            self.assertTrue(artifact["reports"][0]["baseline_run_id"])
            self.assertTrue(artifact["reports"][0]["candidate_run_id"])
            failed = [gate for gate in artifact["reports"][0]["gates"]
                      if not gate["pass"]]
            self.assertTrue(failed)
            self.assertIn("observed", failed[0])
            self.assertIn("threshold", failed[0])


class MaintainabilityTests(unittest.TestCase):
    def test_model_modules_keep_runner_import_boundary(self) -> None:
        """模型模块通过 runner 包和相对内部导入暴露合同，不依赖顶层模块拼接。"""

        import ast

        offenders: list[str] = []
        path = E2E_ROOT / "runner/models.py"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module and (
                node.module == "models" or node.module.startswith("runner.")
            ):
                offenders.append(f"models.py:{node.lineno} from {node.module}")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "models" or alias.name.startswith("runner."):
                        offenders.append(f"models.py:{node.lineno} import {alias.name}")

        self.assertEqual(
            offenders,
            [],
            "runner 模型模块不得依赖顶层同名模块或 runner.* 绝对自引用: "
            + repr(offenders),
        )

        from runner import models

        self.assertEqual(models.__name__, "runner.models")
        self.assertTrue(hasattr(models, "ResolvedConfig"))
