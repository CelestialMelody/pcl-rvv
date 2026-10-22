"""开源子项目布局、文档入口与公共配置检查。

本文件只检查两类事情：

1. **真实的行为合同**：配置覆盖优先级、`check_config` 的校验与报错、
   `config.mk.example` 不含私有值、`make help` 可用、发布树没有已退役入口。
2. **证据边界**：evaluation 不得按路径引用未提交的本地产物。

刻意**不**检查文档里必须出现某句话、某个版本号、某条命令或某个章节顺序：
那类断言把可读的说明文字绑成测试夹具，文档一改写就要同步改测试，
却证明不了任何运行合同。
"""

from pathlib import Path
import re
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ProjectLayoutTest(unittest.TestCase):
    def test_required_directories_and_entrypoints_exist(self):
        # 应用专属资产位于 apps/<app_id>/ 下；共享 schema/build/board 配置留在根 config/。
        required_directories = (
            "doc",
            "apps/lidar_ground_cluster/src",
            "apps/lidar_ground_cluster/include",
            "apps/lidar_ground_cluster/config/datasets",
            "apps/lidar_ground_cluster/config/experiments",
            "apps/lidar_ground_cluster/data/fixtures",
            "runner",
            "data",
            "config/schema",
            "config/builds",
            "config/boards",
        )
        for relative in required_directories:
            with self.subTest(path=relative):
                self.assertTrue((ROOT / relative).is_dir(), f"missing directory: {relative}")

        # 只登记本测试独有的入口文件。doc/*.md 的必存在清单由
        # scripts/check_release.py 的 REQUIRED_FILES 统一维护，避免两处漂移。
        required_files = (
            "Makefile",
            "config.mk.example",
            "requirements.txt",
            "runner/__init__.py",
            "runner/app_registry.py",
            "apps/lidar_ground_cluster/app.yaml",
            "data/README.zh.md",
        )
        for relative in required_files:
            with self.subTest(path=relative):
                self.assertTrue((ROOT / relative).is_file(), f"missing file: {relative}")

    def test_public_config_has_no_private_identity_or_network_values(self):
        config = (ROOT / "config.mk.example").read_text(encoding="utf-8")
        for variable in (
            "PCL_SRC_DIR",
            "RV_INSTALL_DIR",
            "CROSS_COMPILE",
            "PCL_RVV_BOARD_USER",
            "PCL_RVV_BOARD_HOST",
            "PCL_RVV_BOARD_REMOTE_PATH",
        ):
            self.assertRegex(config, rf"(?m)^\s*{variable}\s*[?+:]?=", variable)

        self.assertNotRegex(config, r"(?m)^\s*(?:REMOTE_USER|REMOTE_IP|REMOTE_DIR)\s*[?+:]?=")
        self.assertNotRegex(
            config,
            r"(?m)^\s*(?:PCL_RVV_BOARD_USER|PCL_RVV_BOARD_HOST)\s*[?+:]?=\s*[^<\s#]",
        )
        private_network = r"(?:192\." + r"168\.|10\.\d+\.|172\.(?:1[6-9]|2\d|3[01])\.)"
        private_home = "/" + r"home/[A-Za-z0-9_.-]+"
        self.assertNotRegex(config, private_network)
        self.assertNotRegex(config, rf"(?i)(?:password|private[_-]?key|{private_home})")

    def test_evaluations_do_not_reference_uncommitted_local_artifacts(self):
        """evaluation 不得按路径引用未提交的本地产物。

        ``tmp/e2e`` 和 ``log/board/<具体实例>`` 都可能被清理；一旦按路径引用，
        同一份文档会在产物存在时通过、清理后失真，而发布树里那个目标从来
        就不存在。泛化模板（如 ``log/board/<app_id>/...``）描述的是接口，
        允许保留。
        """

        evaluations = (
            "apps/lidar_ground_cluster/doc/lidar_ground_cluster-evaluation.zh.md",
            "apps/lidar_ground_cluster/doc/lidar_ground_cluster-evaluation.en.md",
            "apps/scan_odometry/doc/scan_odometry-evaluation.zh.md",
            "apps/scan_odometry/doc/scan_odometry-evaluation.en.md",
        )
        for relative in evaluations:
            content = (ROOT / relative).read_text(encoding="utf-8")
            with self.subTest(path=relative):
                self.assertIsNone(
                    re.search(r"tmp/e2e/", content),
                    "evaluation 不得引用未提交的 tmp/e2e 具体实例")
                self.assertIsNone(
                    re.search(r"log/board/[A-Za-z0-9]", content),
                    "evaluation 不得引用 log/board/ 下的具体实例路径")

    def test_public_contract_has_no_retired_archive_surface(self):
        retired_target = "rebuild" + "_board_profiles"
        retired_status = "historical" + "_artifact"
        combined_manifest = "build" + "-manifest.json"
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        profile_script = (ROOT / "scripts/build_profile.py").read_text(encoding="utf-8")
        layer_script = (ROOT / "scripts/build_layers.py").read_text(encoding="utf-8")
        exit_contract = (ROOT / "config/contracts/exit-statuses.yaml").read_text(
            encoding="utf-8")
        self.assertNotIn(retired_target, makefile)
        self.assertNotIn("PROFILE_ARCHIVE_ROOT", makefile)
        self.assertNotIn("APP_ARCHIVE_ROOT", makefile)
        self.assertNotIn('add_parser("archive")', profile_script)
        self.assertNotIn(combined_manifest, layer_script)
        self.assertNotIn(retired_status, exit_contract)

    def test_e2e_config_overrides_shared_test_rvv_config(self):
        """E2E 专用配置必须覆盖共享 test-rvv 配置，避免路径被静默改回默认值。"""
        with tempfile.TemporaryDirectory() as directory:
            temporary = Path(directory)
            shared = temporary / "shared.mk"
            e2e = temporary / "e2e.mk"
            values = {}
            for scope in ("shared", "e2e"):
                source = temporary / f"{scope}-source"
                dependencies = temporary / f"{scope}-dependencies"
                prefix = temporary / f"{scope}-tools/riscv64-unknown-linux-gnu-"
                source.mkdir()
                (dependencies / "pcl-rvv/lib").mkdir(parents=True)
                prefix.parent.mkdir()
                for name in ("gcc", "g++", "objdump"):
                    executable = Path(f"{prefix}{name}")
                    body = "#!/bin/sh\nprintf '/\n'\n" if name == "gcc" else "#!/bin/sh\nexit 0\n"
                    executable.write_text(body, encoding="utf-8")
                    executable.chmod(0o755)
                values[scope] = (source, dependencies, prefix)
            shared_source, shared_dependencies, shared_prefix = values["shared"]
            e2e_source, e2e_dependencies, e2e_prefix = values["e2e"]
            shared.write_text(
                f"PCL_SRC_DIR := {shared_source}\n"
                f"RV_INSTALL_DIR := {shared_dependencies}\n"
                f"CROSS_COMPILE := {shared_prefix}\n",
                encoding="utf-8",
            )
            e2e.write_text(
                f"PCL_SRC_DIR := {e2e_source}\n"
                f"RV_INSTALL_DIR := {e2e_dependencies}\n"
                f"CROSS_COMPILE := {e2e_prefix}\n",
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    "make", "--no-print-directory", "-C", str(ROOT), "-pn", "test_cpp",
                    "APP_ID=lidar_ground_cluster",
                    f"SHARED_CONFIG={shared}", f"E2E_CONFIG={e2e}",
                ],
                check=False,
                capture_output=True,
                text=True,
            )
        self.assertEqual(result.returncode, 0, result.stderr)
        for variable, value in (
            ("PCL_SRC_DIR", str(e2e_source)),
            ("RV_INSTALL_DIR", str(e2e_dependencies)),
            ("CROSS_COMPILE", str(e2e_prefix)),
        ):
            with self.subTest(variable=variable):
                self.assertRegex(
                    result.stdout,
                    rf"(?m)^{variable}\s*:?=\s*{re.escape(value)}$",
                )

    def test_check_config_validates_and_reports_cross_environment(self):
        """配置自检必须验证工具链，并展示实际采用的非敏感路径。"""
        with tempfile.TemporaryDirectory() as directory:
            temporary = Path(directory)
            source = temporary / "pcl"
            dependencies = temporary / "riscv"
            pcl_install = dependencies / "pcl-rvv"
            tools = temporary / "tools"
            source.mkdir()
            (pcl_install / "lib").mkdir(parents=True)
            for name in (
                "boost", "eigen-rvv", "gtest", "flann", "lz4", "hdf5", "zlib", "libpng",
            ):
                (dependencies / name).mkdir()
            tools.mkdir()
            prefix = tools / "riscv64-unknown-linux-gnu-"
            for name in ("gcc", "g++", "objdump"):
                executable = Path(f"{prefix}{name}")
                executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                executable.chmod(0o755)
            qemu = tools / "qemu-riscv64"
            qemu.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            qemu.chmod(0o755)

            arguments = [
                "make", "--no-print-directory", "-C", str(ROOT), "check_config",
                f"PCL_SRC_DIR={source}", f"RV_INSTALL_DIR={dependencies}",
                f"PCL_INSTALL_ROOT={pcl_install}", f"CROSS_COMPILE={prefix}",
                f"QEMU_RISCV64={qemu}",
            ]
            # Resolved paths are detail output: one line by default, values on V=1.
            quiet = subprocess.run(
                arguments, check=False, capture_output=True, text=True,
            )
            valid = subprocess.run(
                [*arguments, "V=1"], check=False, capture_output=True, text=True,
            )
            invalid = subprocess.run(
                [*arguments[:-2], "CROSS_COMPILE=/missing/riscv64-unknown-linux-gnu-",
                 f"QEMU_RISCV64={qemu}"],
                check=False, capture_output=True, text=True,
            )

        self.assertEqual(valid.returncode, 0, valid.stderr)
        for value in (source, dependencies, pcl_install, prefix, qemu):
            with self.subTest(value=value):
                self.assertIn(str(value), valid.stdout)
        self.assertEqual(quiet.returncode, 0, quiet.stderr)
        self.assertIn("[OK]   config:", quiet.stdout)
        for value in (source, dependencies, pcl_install, prefix, qemu):
            with self.subTest(value=value):
                self.assertNotIn(str(value), quiet.stdout)
        self.assertNotEqual(invalid.returncode, 0)
        self.assertIn("CROSS_COMPILE", invalid.stderr)

    def test_clean_keeps_profiles_and_clean_profiles_removes_them(self) -> None:
        """clean 只删可再生输出；profile install 与板卡证据必须是显式动作。"""

        clean = subprocess.run(
            ["make", "--no-print-directory", "-n", "clean"],
            cwd=ROOT, capture_output=True, text=True, check=False)
        self.assertEqual(clean.returncode, 0, clean.stderr)
        self.assertIn("build/riscv", clean.stdout)
        self.assertIn("log/qemu", clean.stdout)
        self.assertNotIn("build/profiles", clean.stdout)
        self.assertNotIn("log/board ", clean.stdout)

        profiles = subprocess.run(
            ["make", "--no-print-directory", "-n", "clean-profiles"],
            cwd=ROOT, capture_output=True, text=True, check=False)
        self.assertEqual(profiles.returncode, 0, profiles.stderr)
        self.assertIn("build/profiles", profiles.stdout)
        self.assertIn("log/board", profiles.stdout)

    def test_build_pcl_reads_the_configured_paths(self) -> None:
        """重建 PCL profile 只需一个 target，路径来自 config.mk。"""

        # config.mk 用 `:=` 赋值，环境变量会被覆盖；命令行变量优先，测试用它验证取值来源。
        completed = subprocess.run(
            ["make", "--no-print-directory", "-n", "build_pcl",
             "PCL_SRC_DIR=/src/pcl", "RV_INSTALL_DIR=/src/riscv",
             "CROSS_COMPILE=/tools/riscv64-", "PROFILE_BUILD_ROOT=/build/profiles"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        for expected in ("--source-root \"/src/pcl\"",
                         "--dependency-root \"/src/riscv\"",
                         "--compiler-prefix \"/tools/riscv64-\"",
                         "--profile-root \"/build/profiles\"",
                         "config/builds/$profile.yaml"):
            self.assertIn(expected, completed.stdout)
        self.assertEqual(completed.stdout.count("build-pcl"), 1)
        self.assertIn("for profile in baseline rvv", completed.stdout)


if __name__ == "__main__":
    unittest.main()
