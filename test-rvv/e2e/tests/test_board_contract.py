"""目标板卡 harness 的行为合同测试。

测试只在临时目录执行本地假二进制，不建立 SSH/rsync 连接。它验证会影响
目标硬件证据可信度的顺序、身份、失败记录与 Make 配置边界。
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
GENERATOR = ROOT / "scripts/generate_evidence_manifest.py"
BOARD_QUICK_RUNNER = ROOT / "scripts/run_board_quick.sh"
COLLECTION_ID_VALIDATOR = ROOT / "scripts/validate_board_collection_id.py"


def load_generator():
    spec = importlib.util.spec_from_file_location("generate_evidence_manifest", GENERATOR)
    if spec is None or spec.loader is None:
        raise AssertionError("cannot load the evidence manifest generator")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def executable(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class EvidenceManifestContractTests(unittest.TestCase):
    def test_board_collection_id_is_validated_before_remote_use(self) -> None:
        valid = subprocess.run(
            [sys.executable, str(COLLECTION_ID_VALIDATOR),
             "evidence-20260918T010203Z"],
            cwd=ROOT, text=True, capture_output=True, check=False)
        self.assertEqual(valid.returncode, 0, valid.stderr)

        for value in (".", "..", "contains/slash", "contains space", "bad'quote"):
            with self.subTest(value=value):
                invalid = subprocess.run(
                    [sys.executable, str(COLLECTION_ID_VALIDATOR), value],
                    cwd=ROOT, text=True, capture_output=True, check=False)
                self.assertEqual(invalid.returncode, 2)
                # Human output is the default; the envelope is one flag away.
                self.assertIn("[FAIL]", invalid.stderr)
                self.assertNotIn('"category"', invalid.stderr)
                self.assertNotIn("Traceback", invalid.stderr)
                machine = subprocess.run(
                    [sys.executable, str(COLLECTION_ID_VALIDATOR), value],
                    cwd=ROOT, text=True, capture_output=True, check=False,
                    env={**__import__("os").environ,
                         "PCL_E2E_OUTPUT_FORMAT": "json"})
                self.assertEqual(machine.returncode, 2)
                self.assertIn('"category": "contract_error"', machine.stderr)

        dry_run = subprocess.run(
            ["make", "--no-print-directory", "-n", "board_run_fresh",
             "APP_ID=lidar_ground_cluster", "BOARD_COLLECTION_ID=fixture"],
            cwd=ROOT, text=True, capture_output=True, check=False)
        self.assertEqual(dry_run.returncode, 0, dry_run.stderr)
        validator = dry_run.stdout.find("validate_board_collection_id.py")
        deployment = dry_run.stdout.find("prepare-deployment")
        self.assertGreaterEqual(validator, 0)
        self.assertGreater(deployment, validator)

    def test_board_runners_reject_parent_directory_collection_id(self) -> None:
        required = (
            "--order-table", "missing-order.tsv", "--output-root", "output",
            "--collection-id", "..", "--baseline-binary", "baseline",
            "--candidate-binary", "candidate", "--baseline-library-path", "lib/a",
            "--candidate-library-path", "lib/b",
        )
        result = subprocess.run(
            ["bash", str(BOARD_QUICK_RUNNER), *required], cwd=ROOT,
            text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("invalid collection id", result.stderr)

    def test_publish_directory_and_generated_text_refuse_existing_outputs(self) -> None:
        generator = load_generator()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            staging = root / "staging"
            target = root / "collection"
            staging.mkdir()
            target.mkdir()
            (staging / "new.txt").write_text("new\n", encoding="utf-8")
            marker = target / "keep.txt"
            marker.write_text("keep\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "refusing overwrite"):
                generator.publish_directory(staging=staging, output=target)
            self.assertEqual(marker.read_text(encoding="utf-8"), "keep\n")
            self.assertTrue((staging / "new.txt").is_file())

            text = root / "generated.txt"
            text.write_text("old\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "refusing overwrite"):
                generator.write_text_new(text, "new\n")
            self.assertEqual(text.read_text(encoding="utf-8"), "old\n")

    def test_generator_direct_entry_can_import_shared_console_output(self) -> None:
        """Direct script execution must not lose the E2E package root."""

        result = subprocess.run(
            [sys.executable, str(GENERATOR), "--help"],
            cwd=ROOT, text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_runtime_closure_retains_soname_and_loader_names(self) -> None:
        from scripts.build_support import runtime_dependency_closure

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            binary = root / "application"
            binary.write_bytes(b"elf-placeholder")
            install = root / "install"
            (install / "lib").mkdir(parents=True)
            dependency_root = root / "dependencies"
            dependency_lib = dependency_root / "boost/lib"
            dependency_lib.mkdir(parents=True)
            library = dependency_lib / "libgomp.so.1.0.0"
            library.write_bytes(b"elf-placeholder")
            (dependency_lib / "libgomp.so.1").symlink_to(library.name)
            sysroot = root / "sysroot"
            loader = sysroot / "lib/ld-linux-riscv64-lp64d.so.1"
            loader.parent.mkdir(parents=True)
            loader.write_bytes(b"loader")
            readelf = root / "riscv64-readelf"
            executable(
                readelf,
                "#!/bin/sh\n"
                "if [ \"$LC_ALL\" = C ] && [ \"$LANG\" = C ] && [ -z \"$LANGUAGE\" ]; then\n"
                "  if [ \"$1\" = -l ]; then\n"
                "    printf '%s\\n' '      [Requesting program interpreter: /lib/ld-linux-riscv64-lp64d.so.1]'\n"
                "  elif [ \"$1\" = -d ] && [ \"$2\" = " + repr(str(binary)) + " ]; then\n"
                "    printf '%s\\n' ' 0x0000000000000001 (NEEDED) Shared library: [libgomp.so.1]'\n"
                "  fi\n"
                "else\n"
                "  printf '%s\\n' '本地化输出无法由机器稳定解析'\n"
                "fi\n",
            )

            with mock.patch.dict(os.environ, {
                    "LANG": "zh_CN.UTF-8", "LC_ALL": "zh_CN.UTF-8",
                    "LANGUAGE": "zh_CN:zh"}, clear=False):
                rows = runtime_dependency_closure(
                    binary, install_prefix=install, dependency_root=dependency_root,
                    sysroot=sysroot, readelf=str(readelf))
            self.assertIn({
                "origin": "dependency", "path": "boost/lib/libgomp.so.1.0.0",
                "needed_names": ["libgomp.so.1"],
            }, rows)
            self.assertIn({
                "origin": "sysroot", "path": "lib/ld-linux-riscv64-lp64d.so.1",
                "needed_names": ["ld-linux-riscv64-lp64d.so.1"],
            }, rows)

    def test_deployment_argument_filter_removes_timing_mode_by_name(self) -> None:
        generator = load_generator()
        arguments = [
            "--frame-id", "frame-0000",
            "--timing-mode", "performance",
            "--adapter", "synthetic_pcd",
        ]

        filtered = generator.without_named_argument(arguments, "--timing-mode")

        self.assertEqual(filtered, [
            "--frame-id", "frame-0000",
            "--adapter", "synthetic_pcd",
        ])

class BoardShellContractTests(unittest.TestCase):
    def test_quick_runner_executes_without_hash_or_evidence_metadata(self) -> None:
        source = BOARD_QUICK_RUNNER.read_text(encoding="utf-8")
        self.assertNotIn("sha256sum", source)
        self.assertNotRegex(source, r"\bstat\b")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fake_bin = root / "fake-bin"
            fake_bin.mkdir()
            executable(fake_bin / "sha256sum", "#!/bin/sh\nexit 99\n")
            binary = (
                "#!/bin/sh\n"
                "printf '{\"timing_mode\":\"%s\",\"library_path\":\"%s\"}\\n' "
                '"${@: -1}" "$LD_LIBRARY_PATH"\n'
            )
            baseline = root / "baseline"
            candidate = root / "candidate"
            executable(baseline, "#!/bin/bash\n" + binary.split("\n", 1)[1])
            executable(candidate, "#!/bin/bash\n" + binary.split("\n", 1)[1])
            table = root / "order.tsv"
            table.write_text(
                "dataset_id\tcase\tframe_id\tpair_index\tsequence_index\tside\trun_id\targs_file\n"
                "synthetic-v1\tsmoke\tframe-0000\t0\t0\tbaseline\trun-b\targs.bin\n"
                "synthetic-v1\tsmoke\tframe-0000\t0\t1\tcandidate\trun-c\targs.bin\n",
                encoding="utf-8",
            )
            (root / "args.bin").write_bytes(b"--frame-id\0frame-0000\0")

            result = subprocess.run(
                [str(BOARD_QUICK_RUNNER), "--order-table", str(table),
                 "--output-root", str(root / "out"), "--collection-id", "quick-1",
                 "--baseline-binary", str(baseline), "--candidate-binary", str(candidate),
                 "--baseline-library-path", "lib/baseline",
                 "--candidate-library-path", "lib/candidate",
                 "--timeout-seconds", "2", "--mode", "correctness"],
                cwd=root, text=True, capture_output=True, check=False,
                env={**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}"},
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            collection = root / "out/quick-1"
            self.assertTrue((collection / "runs/run-b/stdout.jsonl").is_file())
            self.assertTrue((collection / "runs/run-c/stdout.jsonl").is_file())
            self.assertFalse((collection / "collection-metadata.json").exists())
            self.assertFalse((collection / "deployment-manifest.json").exists())
            rows = (collection / "run-status.tsv").read_text(
                encoding="utf-8").splitlines()
            self.assertEqual(len(rows), 3)

    def test_runner_preserves_failure_and_continues_in_isolated_collection(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            baseline = root / "baseline"
            candidate = root / "candidate"
            executable(baseline, "#!/bin/sh\nprintf '%s\\n' '{\"status\":\"success\"}'\n")
            executable(candidate, "#!/bin/sh\nprintf '%s\\n' '{\"status\":\"error\"}'\nexit 7\n")
            table = root / "order.tsv"
            table.write_text(
                "dataset_id\tcase\tframe_id\tpair_index\tsequence_index\tside\trun_id\targs_file\n"
                "synthetic-v1\tsmoke\tframe-0000\t0\t0\tbaseline\trun-b\t\n"
                "synthetic-v1\tsmoke\tframe-0000\t0\t1\tcandidate\trun-c\t\n",
                encoding="utf-8",
            )
            result = subprocess.run(
                [str(BOARD_QUICK_RUNNER), "--order-table", str(table),
                 "--output-root", str(root / "out"), "--collection-id", "collection-1",
                 "--baseline-binary", str(baseline), "--candidate-binary", str(candidate),
                 "--baseline-library-path", "lib/baseline",
                 "--candidate-library-path", "lib/candidate",
                 "--timeout-seconds", "2", "--mode", "correctness"],
                text=True, capture_output=True, check=False,
            )
            self.assertEqual(result.returncode, 5, result.stderr)
            self.assertIn(
                "run failed: run_id=run-c side=candidate cause_exit_code=7 timed_out=false",
                result.stderr,
            )
            records = (root / "out/collection-1/run-status.tsv").read_text(
                encoding="utf-8").splitlines()
            self.assertEqual(records[0], "dataset_id\tcase\tframe_id\tside\trun_id\texit_code\tcause_exit_code\ttimed_out\tstdout_path\tstderr_path")
            self.assertEqual([row.split("\t")[5:8] for row in records[1:]],
                             [["0", "0", "false"], ["5", "7", "false"]])
            self.assertTrue((root / "out/collection-1/runs/run-b/stdout.jsonl").is_file())
            self.assertTrue((root / "out/collection-1/runs/run-c/stdout.jsonl").is_file())
            self.assertTrue((root / "out/collection-1/runs/run-c/stderr.log").is_file())
            before = (root / "out/collection-1/run-status.tsv").read_bytes()
            repeated = subprocess.run(
                [str(BOARD_QUICK_RUNNER), "--order-table", str(table),
                 "--output-root", str(root / "out"), "--collection-id", "collection-1",
                 "--baseline-binary", str(baseline), "--candidate-binary", str(candidate),
                 "--baseline-library-path", "lib/baseline",
                 "--candidate-library-path", "lib/candidate",
                 "--timeout-seconds", "2", "--mode", "correctness"],
                text=True, capture_output=True, check=False,
            )
            self.assertNotEqual(repeated.returncode, 0)
            self.assertEqual(
                (root / "out/collection-1/run-status.tsv").read_bytes(), before)

    def test_runner_uses_side_specific_library_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            binary = "#!/bin/sh\nprintf '{\"library_path\":\"%s\"}\\n' \"$LD_LIBRARY_PATH\"\n"
            baseline = root / "baseline"
            candidate = root / "candidate"
            executable(baseline, binary)
            executable(candidate, binary)
            table = root / "order.tsv"
            table.write_text(
                "dataset_id\tcase\tframe_id\tpair_index\tsequence_index\tside\trun_id\targs_file\n"
                "synthetic-v1\tsmoke\tframe-0000\t0\t0\tbaseline\trun-b\t\n"
                "synthetic-v1\tsmoke\tframe-0000\t0\t1\tcandidate\trun-c\t\n",
                encoding="utf-8",
            )
            result = subprocess.run(
                [str(BOARD_QUICK_RUNNER), "--order-table", str(table),
                 "--output-root", str(root / "out"), "--collection-id", "collection-ld",
                 "--baseline-binary", str(baseline), "--candidate-binary", str(candidate),
                 "--baseline-library-path", "lib/baseline",
                 "--candidate-library-path", "lib/candidate",
                 "--timeout-seconds", "2", "--mode", "correctness"],
                text=True, capture_output=True, check=False, cwd=root,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            baseline_row = json.loads((root / "out/collection-ld/runs/run-b/stdout.jsonl").read_text())
            candidate_row = json.loads((root / "out/collection-ld/runs/run-c/stdout.jsonl").read_text())
            self.assertEqual(baseline_row["library_path"], "lib/baseline")
            self.assertEqual(candidate_row["library_path"], "lib/candidate")

    def test_runner_uses_side_specific_dynamic_loader_when_deployed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            binary = (
                "#!/bin/sh\n"
                "printf '{\"library_path\":\"%s\",\"loader_used\":%s}\\n' "
                '"$LD_LIBRARY_PATH" "${LOADER_USED:-0}"\n'
            )
            loader = (
                "#!/bin/sh\n"
                "test \"$1\" = --library-path || exit 91\n"
                "library_path=$2\n"
                "shift 2\n"
                "LOADER_USED=1 LD_LIBRARY_PATH=\"$library_path\" exec \"$@\"\n"
            )
            baseline = root / "baseline"
            candidate = root / "candidate"
            executable(baseline, binary)
            executable(candidate, binary)
            for side in ("baseline", "candidate"):
                library_dir = root / "lib" / side
                library_dir.mkdir(parents=True)
                executable(library_dir / "ld-linux-riscv64-lp64d.so.1", loader)
            table = root / "order.tsv"
            table.write_text(
                "dataset_id\tcase\tframe_id\tpair_index\tsequence_index\tside\trun_id\targs_file\n"
                "synthetic-v1\tsmoke\tframe-0000\t0\t0\tbaseline\trun-b\t\n"
                "synthetic-v1\tsmoke\tframe-0000\t0\t1\tcandidate\trun-c\t\n",
                encoding="utf-8",
            )

            result = subprocess.run(
                [str(BOARD_QUICK_RUNNER), "--order-table", str(table),
                 "--output-root", str(root / "out"), "--collection-id", "collection-loader",
                 "--baseline-binary", str(baseline), "--candidate-binary", str(candidate),
                 "--baseline-library-path", "lib/baseline",
                 "--candidate-library-path", "lib/candidate",
                 "--timeout-seconds", "2", "--mode", "correctness"],
                text=True, capture_output=True, check=False, cwd=root,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            for run_id, expected_path in (
                ("run-b", "lib/baseline"), ("run-c", "lib/candidate"),
            ):
                row = json.loads((
                    root / f"out/collection-loader/runs/{run_id}/stdout.jsonl"
                ).read_text())
                self.assertEqual(row, {
                    "library_path": expected_path,
                    "loader_used": 1,
                })


class MakeBoundaryTests(unittest.TestCase):
    def test_fetch_board_logs_uses_staging_and_no_replace_publish(self) -> None:
        result = self.run_make(
            "-n", "fetch_board_logs", "APP_ID=lidar_ground_cluster",
            "PCL_RVV_BOARD_USER=<ssh-user>",
            "PCL_RVV_BOARD_HOST=<board-host>",
            "BOARD_ACTIVE_DEPLOYMENT_PATH=/remote/exact",
            "BOARD_COLLECTION_ID=fixture")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("mktemp -d", result.stdout)
        self.assertIn("publish-directory", result.stdout)
        final_root = ROOT / "log/board/lidar_ground_cluster/fixture"
        self.assertNotIn(
            f'mkdir -p "{final_root}"',
            result.stdout)

    def run_make(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["make", "--no-print-directory", "-C", str(ROOT), *arguments],
            text=True, capture_output=True, check=False,
        )

    def test_host_only_target_does_not_require_board_values(self) -> None:
        result = self.run_make("status")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("PCL_RVV_BOARD_", result.stderr)

    def test_board_dry_run_uses_noninteractive_bounded_ssh(self) -> None:
        result = self.run_make(
            "-n", "board_preflight", "APP_ID=lidar_ground_cluster",
            "PCL_RVV_BOARD_USER=<ssh-user>",
            "PCL_RVV_BOARD_HOST=<board-host>",
            "BOARD_ACTIVE_DEPLOYMENT_PATH=/remote/exact",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        for option in (
            "BatchMode=yes", "PasswordAuthentication=no",
            "KbdInteractiveAuthentication=no", "NumberOfPasswordPrompts=0",
            "StrictHostKeyChecking=yes", "ConnectTimeout=10",
        ):
            self.assertIn(option, result.stdout)

    def test_prepare_board_deploy_is_a_host_only_fresh_tree_target(self) -> None:
        result = self.run_make(
            "-n", "prepare_board_deploy", "APP_ID=lidar_ground_cluster")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("--baseline-verification", result.stdout)
        self.assertNotIn("--candidate-verification", result.stdout)
        self.assertIn("--quick-runner", result.stdout)
        self.assertIn('--app-id "lidar_ground_cluster"', result.stdout)
        self.assertIn("prepare-deployment", result.stdout)
        self.assertIn("synthetic-smoke.yaml", result.stdout)

    def test_long_user_targets_use_progress_wrappers_and_debug_logs(self) -> None:
        test_cpp = self.run_make(
            "-n", "test_cpp", "APP_ID=lidar_ground_cluster")
        self.assertEqual(test_cpp.returncode, 0, test_cpp.stderr)
        self.assertGreaterEqual(test_cpp.stdout.count("run_logged_progress.py"), 2)
        self.assertIn("compile.log", test_cpp.stdout)
        self.assertIn("run.log", test_cpp.stdout)

        qemu = self.run_make(
            "-n", "qemu_smoke", "APP_ID=lidar_ground_cluster")
        self.assertEqual(qemu.returncode, 0, qemu.stderr)
        self.assertIn("run_logged_progress.py", qemu.stdout)
        self.assertIn("qemu-smoke.log", qemu.stdout)

        board = self.run_make(
            "-n", "board_run_fresh", "APP_ID=lidar_ground_cluster",
            "PCL_RVV_BOARD_USER=<ssh-user>",
            "PCL_RVV_BOARD_HOST=<board-host>",
            "PCL_RVV_BOARD_REMOTE_PATH=/remote/path",
            "BOARD_COLLECTION_ID=fixture-progress")
        self.assertEqual(board.returncode, 0, board.stderr)
        self.assertIn("log/board-workflow/lidar_ground_cluster/fixture-progress", board.stdout)
        self.assertIn("--no-record-command", board.stdout)
        self.assertIn("runner.correctness board-collection", board.stdout)
