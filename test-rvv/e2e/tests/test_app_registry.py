"""应用描述符注册表的行为合同测试。

测试只使用临时目录构造描述符，不依赖真实应用源码。它验证共享 harness 依赖的四条边界：
合法描述符可解析、未知应用失败关闭、缺少描述符的真实应用目录失败关闭、以及路径逃逸或字段
缺失必须被拒绝。
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from runner.app_registry import AppRegistryError, list_app_ids, load_app


VALID = """schema_version: 4
app_id: sample_app
binary_name: sample_app
source_dir: apps/sample_app/src
sources:
  - main.cpp
include_dirs:
  - apps/sample_app/include
app_test_source: apps/sample_app/tests/test_sample.cpp
dataset_config_dir: apps/sample_app/config/datasets
experiment_config_dir: apps/sample_app/config/experiments
fixture_dir: apps/sample_app/data/fixtures
required_pcl_modules: [common]
"""


class AppRegistryTests(unittest.TestCase):
    def _root(self, directory: str, body: str = VALID) -> Path:
        root = Path(directory)
        app = root / "apps/sample_app"
        (app / "src").mkdir(parents=True)
        (app / "include").mkdir()
        (app / "config/schema").mkdir(parents=True)
        (app / "src/main.cpp").write_text("// fixture\n", encoding="utf-8")
        (app / "include/types.h").write_text("// fixture\n", encoding="utf-8")
        (app / "config/schema/dataset.schema.yaml").write_text("a\n", encoding="utf-8")
        (app / "config/schema/experiment.schema.yaml").write_text("a\n", encoding="utf-8")
        (app / "app.yaml").write_text(body, encoding="utf-8")
        return root

    def test_valid_descriptor_resolves_paths(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._root(directory)
            app = load_app(root, "sample_app")
            self.assertEqual(list_app_ids(root), ("sample_app",))
            self.assertEqual(
                [path.relative_to(root).as_posix() for path in app.source_paths(root)],
                ["apps/sample_app/src/main.cpp"],
            )

    def test_current_repository_has_only_scan_odometry_as_the_second_app(self) -> None:
        app_ids = list_app_ids(ROOT)
        self.assertEqual(app_ids, ("lidar_ground_cluster", "scan_odometry"))
        self.assertEqual(load_app(ROOT, "lidar_ground_cluster").schema_version, 4)
        scan = load_app(ROOT, "scan_odometry")
        self.assertEqual(scan.schema_version, 4)
        self.assertEqual(scan.binary_name, "scan_odometry")
        self.assertEqual(scan.source_dir, "apps/scan_odometry/src")
        self.assertEqual(scan.include_dirs, ("apps/scan_odometry/include",))
        self.assertEqual(
            scan.app_test_source,
            "apps/scan_odometry/tests/test_pipeline.cpp",
        )

    def test_unknown_app_id_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._root(directory)
            with self.assertRaisesRegex(AppRegistryError, "unknown app_id"):
                load_app(root, "missing_app")

    def test_real_application_without_descriptor_fails_closed(self) -> None:
        """目录里出现源码却没有描述符时不能被静默忽略。"""

        with tempfile.TemporaryDirectory() as directory:
            root = self._root(directory)
            (root / "apps/sample_app/app.yaml").unlink()
            with self.assertRaisesRegex(AppRegistryError, "no app.yaml"):
                list_app_ids(root)

    def test_plan_only_application_directory_is_tolerated(self) -> None:
        """只有计划、没有源码的应用目录可以暂时没有描述符。"""

        with tempfile.TemporaryDirectory() as directory:
            root = self._root(directory)
            planned = root / "apps/planned_app/plan"
            planned.mkdir(parents=True)
            self.assertEqual(list_app_ids(root), ("sample_app",))

    def test_missing_field_and_path_escape_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = self._root(directory)
            (root / "apps/sample_app/app.yaml").write_text(
                VALID.replace("fixture_dir: apps/sample_app/data/fixtures\n", ""),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(AppRegistryError, "missing fields"):
                load_app(root, "sample_app")

        with tempfile.TemporaryDirectory() as directory:
            root = self._root(directory)
            (root / "apps/sample_app/app.yaml").write_text(
                VALID.replace("apps/sample_app/src", "../escape/src"),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(AppRegistryError, "safe relative path"):
                load_app(root, "sample_app")

if __name__ == "__main__":
    unittest.main()
