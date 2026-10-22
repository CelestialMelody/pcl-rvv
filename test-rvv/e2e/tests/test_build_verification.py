"""当前应用构建配置与退出状态合同。

本文件只使用描述符、临时目录和 Make dry-run。它不构建 PCL、不运行 QEMU，也不连接板卡。
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys
import unittest
from unittest import mock

import yaml
from jsonschema import Draft202012Validator


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))




class AppModuleContracts(unittest.TestCase):
    def test_test_cpp_uses_current_quality_presence_checker(self) -> None:
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        self.assertIn("check_quality_presence_contract", makefile)
        self.assertNotIn("load_frame_records", makefile)

    def test_make_requires_explicit_application_identity(self) -> None:
        result = subprocess.run(
            ["make", "--no-print-directory", "require_app_id", "APP_ID="],
            cwd=ROOT, text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("APP_ID is required", result.stderr)
        unknown = subprocess.run(
            ["make", "--no-print-directory", "-n", "board_run", "APP_ID=missing_app"],
            cwd=ROOT, text=True, capture_output=True, check=False)
        self.assertEqual(unknown.returncode, 2)
        self.assertIn("APP_ID is not registered", unknown.stderr)
        self.assertNotIn("Traceback", unknown.stderr)

        unsupported = subprocess.run(
            ["make", "--no-print-directory", "-n", "test_cpp",
             "APP_ID=scan_odometry"],
            cwd=ROOT, text=True, capture_output=True, check=False)
        self.assertEqual(unsupported.returncode, 2)
        self.assertIn("supports only APP_ID=lidar_ground_cluster", unsupported.stderr)

    def test_groundcluster_and_scan_odometry_declare_closed_subsets(self) -> None:
        from runner.app_registry import load_app
        from scripts.build_profile import load_profile

        shared = set(load_profile(ROOT / "config/builds/baseline.yaml").module_set.modules)
        ground = load_app(ROOT, "lidar_ground_cluster")
        scan = load_app(ROOT, "scan_odometry")
        self.assertLessEqual(set(ground.required_pcl_modules), shared)
        self.assertLessEqual(set(scan.required_pcl_modules), shared)
        self.assertNotIn("registration", ground.required_pcl_modules)
        self.assertIn("registration", scan.required_pcl_modules)

    def test_application_link_line_uses_only_declared_modules(self) -> None:
        from runner.app_registry import load_app
        from scripts.build_profile import app_link_libraries, load_profile

        profile = load_profile(ROOT / "config/builds/baseline.yaml")
        ground = load_app(ROOT, "lidar_ground_cluster")
        libraries = app_link_libraries(profile, ground.required_pcl_modules)
        self.assertIn("-lpcl_segmentation", libraries)
        self.assertNotIn("-lpcl_registration", libraries)
        self.assertNotIn("-Wl,--no-as-needed", libraries)


class ExitStatusContracts(unittest.TestCase):
    def test_contract_is_schema_valid_and_matches_code(self) -> None:
        from runner.exit_status import EXIT_STATUSES, load_exit_status_contract

        contract = load_exit_status_contract()
        schema = yaml.safe_load(
            (ROOT / "config/schema/exit-statuses.schema.yaml").read_text(encoding="utf-8"))
        Draft202012Validator(schema).validate(contract)
        self.assertEqual(
            {name: row["exit_code"] for name, row in contract["statuses"].items()},
            EXIT_STATUSES,
        )
        self.assertNotIn("config.mk", json.dumps(contract, sort_keys=True))
        allowed = set(EXIT_STATUSES.values())
        source = (ROOT / "scripts" / "run_board_quick.sh").read_text(encoding="utf-8")
        used = {int(value) for value in re.findall(r"\bexit ([0-9]+)\b", source)}
        self.assertLessEqual(used, allowed, "run_board_quick.sh")

    def test_external_failure_keeps_project_code_separate_from_cause(self) -> None:
        from runner.exit_status import machine_error
        from runner.models import FrameExecutionRecord
        from scripts.build_support import ExternalCommandError, run

        payload = machine_error("external_command_failure", "SSH probe failed",
                                cause_exit_code=255)
        self.assertNotEqual(payload["exit_code"], payload["cause_exit_code"])
        self.assertEqual(payload["cause_exit_code"], 255)
        with self.assertRaises(ValueError):
            machine_error("contract_error", "mixed hierarchy", cause_exit_code=7)
        with self.assertRaises(ValueError):
            machine_error("unknown_status", "must fail closed")
        with self.assertRaises(ValueError):
            machine_error("external_command_failure", "zero is not a failure",
                          cause_exit_code=0)
        with mock.patch("scripts.build_support.subprocess.run", return_value=
                        subprocess.CompletedProcess(["fixture"], 7, stdout="failed")):
            with self.assertRaises(ExternalCommandError) as captured:
                run(["fixture"])
        self.assertEqual(captured.exception.cause_exit_code, 7)
        with self.assertRaisesRegex(ValueError, "project success or external failure"):
            FrameExecutionRecord(
                dataset_id="fixture", frame_id="frame", source_sha256="a" * 64,
                argv=("app",), stdout="", stderr="", parsed_json=None,
                exit_code=2, cause_exit_code=7, timed_out=False,
                started_at_utc="start", finished_at_utc="finish",
                wall_clock_ms=0.0, failure_category="execution",
                failure_reason="fixture")
        base = dict(
            dataset_id="fixture", frame_id="frame", source_sha256="a" * 64,
            argv=("app",), stdout="", stderr="", parsed_json=None,
            timed_out=False, started_at_utc="start", finished_at_utc="finish",
            wall_clock_ms=0.0, failure_category="execution",
            failure_reason="fixture")
        with self.assertRaisesRegex(ValueError, "non-zero cause_exit_code"):
            FrameExecutionRecord(exit_code=5, cause_exit_code=None, **base)
        with self.assertRaisesRegex(ValueError, "both be absent or present"):
            FrameExecutionRecord(exit_code=None, cause_exit_code=7, **base)

    def test_board_runners_map_missing_operands_to_contract_error(self) -> None:
        result = subprocess.run(
            [str(ROOT / "scripts" / "run_board_quick.sh"), "--mode"],
            cwd=ROOT, text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 2, result.stderr)



if __name__ == "__main__":
    unittest.main()
