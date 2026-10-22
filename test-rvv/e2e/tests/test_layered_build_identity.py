"""PCL module-set 配置与最小部署输出合同。"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tempfile
import unittest

import sys


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.build_profile import (  # noqa: E402
    BuildContractError,
    PclBuildLayout,
    load_profile,
    normalized_cmake_args,
)
from scripts.build_layers import build_application  # noqa: E402
from scripts.pcl_module_set import MODULE_DEPENDENCIES, load_module_set  # noqa: E402
from scripts.generate_evidence_manifest import prepare_deployment  # noqa: E402


class ModuleSetContracts(unittest.TestCase):
    def test_all_profiles_share_a_closed_module_set_with_registration(self) -> None:
        profiles = [
            load_profile(path) for path in sorted((ROOT / "config/builds").glob("*.yaml"))
        ]
        self.assertEqual({profile.module_set.module_set_id for profile in profiles}, {"e2e-full"})
        self.assertIn("registration", profiles[0].module_set.modules)
        self.assertEqual(profiles[0].module_set.missing_dependencies, ())

        args = normalized_cmake_args(
            profiles[0], PclBuildLayout.for_profile(Path("/tmp/profiles"), "baseline"),
            source_root=Path("/src/pcl"), dependency_root=Path("/deps"),
            compiler_prefix="/tool/bin/riscv64-unknown-linux-gnu-",
        )
        self.assertIn("-DBUILD_registration=ON", args)
        self.assertIn("-DBUILD_io=OFF", args)

    def test_module_set_rejects_unknown_duplicate_and_open_dependency_graph(self) -> None:
        base = {
            "schema_version": 1,
            "config_type": "pcl_module_set",
            "module_set_id": "fixture",
            "modules": ["common"],
        }
        mutations = (
            {**base, "modules": ["common", "not_a_pcl_module"]},
            {**base, "modules": ["common", "common"]},
            {**base, "modules": ["registration", "common"]},
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            schema = ROOT / "config/schema/pcl-module-set.schema.yaml"
            for index, payload in enumerate(mutations):
                with self.subTest(index=index):
                    path = root / f"case-{index}.yaml"
                    path.write_text(json.dumps(payload), encoding="utf-8")
                    with self.assertRaises(BuildContractError):
                        load_module_set(path, schema_path=schema)

    def test_selected_module_dependencies_match_pcl_cmake(self) -> None:
        module_set = load_profile(ROOT / "config/builds/baseline.yaml").module_set
        repository = ROOT.parents[1]
        for module in module_set.modules:
            text = (repository / module / "CMakeLists.txt").read_text(encoding="utf-8")
            match = __import__("re").search(r"^set\(SUBSYS_DEPS([^)]*)\)", text, __import__("re").MULTILINE)
            self.assertIsNotNone(match, module)
            actual = tuple(sorted(match.group(1).split()))
            self.assertEqual(tuple(sorted(MODULE_DEPENDENCIES[module])), actual, module)


class BuildEntryContracts(unittest.TestCase):
    def test_formal_cli_and_make_dry_run_propagate_app_id_without_lidar_leakage(self) -> None:
        missing = subprocess.run(
            [sys.executable, "scripts/build_profile.py", "qemu-smoke",
             "--experiment", "future.yaml", "--output-root", "build/profiles",
             "--app-root", "build/apps", "--dependency-root", "/deps",
             "--compiler-prefix", "riscv-", "--qemu", "qemu", "--summary", "out.json"],
            cwd=ROOT, text=True, capture_output=True, check=False,
        )
        self.assertEqual(missing.returncode, 2)
        self.assertIn("--app-id", missing.stderr)

        planned = subprocess.run(
            ["make", "-n", "--no-print-directory", "qemu_smoke",
             "APP_ID=scan_odometry",
             "APP_BUILD_ROOT=/tmp/fresh-scan-build",
             "EXPERIMENT=apps/scan_odometry/config/experiments/future.yaml"],
            cwd=ROOT, text=True, capture_output=True, check=False,
        )
        self.assertEqual(planned.returncode, 0, planned.stderr)
        self.assertIn('--app-id "scan_odometry"', planned.stdout)
        self.assertIn('--app-root "/tmp/fresh-scan-build"', planned.stdout)
        self.assertNotIn("apps/lidar_ground_cluster", planned.stdout)
        self.assertNotIn("verify-app", planned.stdout)
        self.assertNotIn("BUILD_VERIFICATION_MODE", planned.stdout)

    def test_invalid_existing_application_fails_without_moving_or_overwriting_it(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            existing = root / "apps/lidar_ground_cluster/baseline"
            existing.mkdir(parents=True)
            marker = existing / "old-binary"
            marker.write_text("preserve\n", encoding="utf-8")
            with self.assertRaisesRegex(BuildContractError, "choose a new APP_BUILD_ROOT"):
                build_application(
                    ROOT / "config/builds/baseline.yaml",
                    profile_root=root / "missing-profiles", app_root=root / "apps",
                    app_id="lidar_ground_cluster", dependency_root=root / "missing-deps",
                    compiler_prefix="missing-toolchain-",
                )
            self.assertEqual(marker.read_text(encoding="utf-8"), "preserve\n")

    def test_deployment_refuses_existing_output_before_reading_build_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "deployment"
            output.mkdir()
            marker = output / "keep.txt"
            marker.write_text("preserve\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "refusing overwrite"):
                prepare_deployment(
                    e2e_root=ROOT, experiment=Path("missing.yaml"),
                    profile_root=Path("missing-profiles"), app_root=Path("missing-apps"),
                    app_id="lidar_ground_cluster", dependency_root=Path("missing-deps"),
                    compiler_prefix="missing-compiler-", output=output,
                    quick_runner=Path("missing-quick-runner"),
                )
            self.assertEqual(marker.read_text(), "preserve\n")


if __name__ == "__main__":
    unittest.main()
