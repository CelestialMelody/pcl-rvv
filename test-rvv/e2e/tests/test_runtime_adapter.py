"""共享 RuntimeAdapter ABI、loader 与错误映射的行为合同测试。

本文件做什么：固定共享 ABI（运行时适配器接口）、descriptor v4 和 adapter loader 的失败关闭边界。
边界用临时目录中的 fixture 应用与 fixture adapter 覆盖；
Phase 5B 之后两个真实应用也已有 ``runtime_adapter.py``，因此文件末尾另有针对真实 adapter 的
加载断言。这里把 loader 必须失败关闭的边界固定下来：

- adapter 必须是从选中应用目录内加载的普通非 symlink 文件；
- 模块 origin 必须等于派生路径；
- 五项 callable 的名称、参数顺序、参数数量必须精确匹配，不接受默认参数、``*args`` 或 ``**kwargs``；
- adapter 通过正常 Python 导入加载 app-local runtime；loader 不递归扫描或静态审计导入图；
- schema_provider 返回的文件必须位于该应用的 config/schema 目录；
- 每次调用后必须校验返回 dataclass、字段类型、枚举、SHA 和 identity 一致性；
- ``AdapterContractError`` / ``AdapterPreflightError`` / 未预期异常分别映射到项目稳定
  ``contract_error`` / ``preflight_error`` / ``internal_error``。

测试只使用临时目录和内存对象，不调用真实 runner、QEMU、SSH 或板卡。
"""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from runner.app_registry import (  # noqa: E402
    AdapterContractError,
    AdapterPreflightError,
    AppRegistryError,
    BoardInvocation,
    CommonFrameEnvelope,
    FrameIdentity,
    ParsedAppOutput,
    RuntimeAdapter,
    SchemaContract,
    adapter_error_category,
    load_runtime_adapter,
)
from runner.exit_status import EXIT_STATUSES  # noqa: E402


APP_ID = "sample_app"

# fixture adapter 通过正常 Python 导入使用 app-local runtime。应用目录不单独加入 sys.path；
# E2E 根提供 apps.<app_id> 包路径，loader 仍只直接加载固定 adapter 文件。
ADAPTER_SOURCE = '''"""Fixture runtime adapter used by the shared loader contract tests."""

from __future__ import annotations

import hashlib
from pathlib import Path

from runner.app_registry import (
    BoardInvocation,
    CommonFrameEnvelope,
    FrameIdentity,
    ParsedAppOutput,
    SchemaContract,
)
from runner.models import CorrectnessReport
from apps.__APP_ID__.runtime import config_schema


def _identity(frame):
    return FrameIdentity(
        app_id="__APP_ID__",
        dataset_id="fixture-dataset",
        frame_id=str(frame["frame_id"]),
        source_sha256=str(frame["source_sha256"]),
        case="case-0",
        mode="provided",
        run_id="run-0",
        side="baseline",
    )


def schema_provider(config_type):
    path = Path(__file__).resolve().parent / "config" / "schema" / (config_type + ".schema.yaml")
    return SchemaContract(
        config_type=config_type,
        schema_path=path,
        schema_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        semantic_validator=lambda config, target: None,
    )


def expand_arguments(resolved, frame):
    return ("--frame-id", str(frame["frame_id"]), config_schema.marker())


def parse_output(path, identity):
    return ParsedAppOutput(
        envelope=CommonFrameEnvelope(
            schema_version=2,
            identity=identity,
            status="success",
            error_code="none",
            error_message="",
            timing_mode="correctness",
            full_e2e_ms=1.5,
        ),
        app_payload={"frame_pair_id": "pair-0"},
    )


def compare_correctness(baseline, candidate, thresholds):
    return CorrectnessReport(
        dataset_id="fixture-dataset",
        frame_id="frame-0",
        baseline_run_id="baseline-run",
        candidate_run_id="candidate-run",
        case="case-0",
        gates=(),
        correctness_pass=True,
        quality_status="ok",
        eligible_for_performance=True,
    )


def build_board_argv(resolved, side, frame):
    return BoardInvocation(argv=("fixture-binary", "--side", side), identity=_identity(frame))
'''

RUNTIME_INIT = '"""Fixture app-local runtime package."""\n'
RUNTIME_CONFIG_SCHEMA = (
    '"""Fixture app-local runtime module."""\n'
    "\n"
    "\n"
    "def marker():\n"
    '    return "fixture-runtime"\n'
)

DATASET_SCHEMA = "config_type: dataset\n"
EXPERIMENT_SCHEMA = "config_type: experiment\n"

def _descriptor(app_id: str) -> str:
    return (
        "schema_version: 4\n"
        f"app_id: {app_id}\n"
        f"binary_name: {app_id}\n"
        f"source_dir: apps/{app_id}/src\n"
        "sources:\n"
        "  - main.cpp\n"
        f"include_dirs:\n  - apps/{app_id}/include\n"
        f"app_test_source: apps/{app_id}/tests/test.cpp\n"
        f"dataset_config_dir: apps/{app_id}/config/datasets\n"
        f"experiment_config_dir: apps/{app_id}/config/experiments\n"
        f"fixture_dir: apps/{app_id}/data/fixtures\n"
        "required_pcl_modules: [common]\n"
    )


class RuntimeAdapterLoaderTests(unittest.TestCase):
    """loader 的失败关闭边界和调用后校验。"""

    def setUp(self) -> None:
        # 每个用例使用独立临时根；清掉可能残留的 apps.* / adapter 模块，避免跨用例污染。
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name)
        self._path_entries: list[str] = []
        self.addCleanup(self._restore_sys_path)
        for name in list(sys.modules):
            if name == "apps" or name.startswith(f"apps.{APP_ID}") or name.startswith(
                    f"pcl_e2e_app_{APP_ID}"):
                del sys.modules[name]

    def _restore_sys_path(self) -> None:
        for entry in self._path_entries:
            if entry in sys.path:
                sys.path.remove(entry)

    def _install_on_path(self) -> None:
        entry = str(self.root)
        sys.path.insert(0, entry)
        self._path_entries.append(entry)

    def _build(
        self,
        *,
        app_id: str = APP_ID,
        adapter_source: str | None = ADAPTER_SOURCE,
        extra_modules: dict[str, str] | None = None,
    ) -> Path:
        """构造一个 v4 fixture 应用，返回其应用目录。"""

        app = self.root / "apps" / app_id
        (app / "src").mkdir(parents=True)
        (app / "include").mkdir()
        (app / "tests").mkdir()
        (app / "config/schema").mkdir(parents=True)
        (app / "runtime").mkdir()
        (app / "src/main.cpp").write_text("// fixture\n", encoding="utf-8")
        (app / "include/public.h").write_text("// fixture\n", encoding="utf-8")
        (app / "tests/test.cpp").write_text("// fixture\n", encoding="utf-8")
        (app / "config/schema/dataset.schema.yaml").write_text(DATASET_SCHEMA, encoding="utf-8")
        (app / "config/schema/experiment.schema.yaml").write_text(
            EXPERIMENT_SCHEMA, encoding="utf-8")
        (app / "runtime/__init__.py").write_text(RUNTIME_INIT, encoding="utf-8")
        (app / "runtime/config_schema.py").write_text(
            RUNTIME_CONFIG_SCHEMA, encoding="utf-8")
        for relative, body in (extra_modules or {}).items():
            target = app / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body, encoding="utf-8")
        if adapter_source is not None:
            (app / "runtime_adapter.py").write_text(
                adapter_source.replace("__APP_ID__", app_id), encoding="utf-8")
        (app / "app.yaml").write_text(
            _descriptor(app_id), encoding="utf-8")
        self._install_on_path()
        return app

    def _load(self, app_id: str = APP_ID) -> RuntimeAdapter:
        return load_runtime_adapter(self.root, app_id)

    # --- 正向路径 ---------------------------------------------------------

    def test_valid_adapter_exposes_all_five_validated_callables(self) -> None:
        self._build()
        adapter = self._load()
        self.assertIsInstance(adapter, RuntimeAdapter)
        self.assertEqual(adapter.app_id, APP_ID)
        self.assertEqual(adapter.module_name, f"pcl_e2e_app_{APP_ID}_runtime_adapter")
        self.assertEqual(
            adapter.module_origin,
            (self.root / "apps" / APP_ID / "runtime_adapter.py").resolve().as_posix(),
        )
        for name in ("schema_provider", "expand_arguments", "parse_output",
                     "compare_correctness", "build_board_argv"):
            with self.subTest(callable=name):
                self.assertTrue(callable(getattr(adapter, name)))

    def test_normal_app_local_import_resolves_without_app_directory_on_path(self) -> None:
        """应用目录不直接加入 sys.path 时，正常包导入仍能加载 runtime。"""

        app = self._build()
        self.assertNotIn(str(app), sys.path)
        adapter = self._load()
        arguments = adapter.expand_arguments(object(), {
            "frame_id": "frame-0", "source_sha256": "b" * 64})
        self.assertIn("fixture-runtime", arguments)

    def test_abi_dataclasses_are_frozen(self) -> None:
        identity = FrameIdentity(
            app_id=APP_ID, dataset_id="ds", frame_id="f0", source_sha256="b" * 64,
            case="case-0", mode="provided", run_id="run-0", side="baseline")
        with self.assertRaises(Exception):
            identity.frame_id = "other"  # type: ignore[misc]
        envelope = CommonFrameEnvelope(
            schema_version=2, identity=identity, status="success", error_code="none",
            error_message="", timing_mode="correctness",
            full_e2e_ms=1.0)
        with self.assertRaises(Exception):
            envelope.status = "error"  # type: ignore[misc]

    # --- adapter 缺失 / 形状错误 ------------------------------------------

    def test_missing_adapter_file_fails_closed(self) -> None:
        self._build(adapter_source=None)
        with self.assertRaises(AdapterContractError):
            self._load()

    def test_adapter_symlink_fails_closed(self) -> None:
        app = self._build()
        adapter = app / "runtime_adapter.py"
        real = app / "runtime_adapter_real.py"
        adapter.rename(real)
        adapter.symlink_to(real)
        with self.assertRaises((AppRegistryError, AdapterContractError)):
            self._load()

    def test_adapter_directory_fails_closed(self) -> None:
        app = self._build(adapter_source=None)
        (app / "runtime_adapter.py").mkdir()
        with self.assertRaises((AppRegistryError, AdapterContractError)):
            self._load()

    def test_origin_mismatch_fails_closed(self) -> None:
        self._build()
        import runner.app_registry as registry

        real_spec = registry._spec_from_file_location

        def fake_spec(name, location, *args, **kwargs):
            spec = real_spec(name, location, *args, **kwargs)
            if spec is not None:
                spec.origin = str(self.root / "elsewhere" / "runtime_adapter.py")
            return spec

        with mock.patch.object(registry, "_spec_from_file_location", side_effect=fake_spec):
            with self.assertRaisesRegex(AdapterContractError, "origin"):
                self._load()

    def test_missing_required_callable_fails_closed(self) -> None:
        source = ADAPTER_SOURCE.replace(
            "def compare_correctness(baseline, candidate, thresholds):",
            "def _renamed_compare(baseline, candidate, thresholds):")
        self._build(adapter_source=source)
        with self.assertRaisesRegex(AdapterContractError, "compare_correctness"):
            self._load()

    def test_non_callable_export_fails_closed(self) -> None:
        source = ADAPTER_SOURCE.replace(
            "def build_board_argv(resolved, side, frame):",
            "build_board_argv = 3\n\n\ndef _renamed_build_board_argv(resolved, side, frame):")
        self._build(adapter_source=source)
        with self.assertRaisesRegex(AdapterContractError, "build_board_argv"):
            self._load()

    def test_wrong_parameter_name_fails_closed(self) -> None:
        source = ADAPTER_SOURCE.replace(
            "def expand_arguments(resolved, frame):", "def expand_arguments(config, frame):")
        self._build(adapter_source=source)
        with self.assertRaisesRegex(AdapterContractError, "expand_arguments"):
            self._load()

    def test_wrong_parameter_count_fails_closed(self) -> None:
        source = ADAPTER_SOURCE.replace(
            "def parse_output(path, identity):", "def parse_output(path, identity, extra):")
        self._build(adapter_source=source)
        with self.assertRaisesRegex(AdapterContractError, "parse_output"):
            self._load()

    def test_default_argument_fails_closed(self) -> None:
        source = ADAPTER_SOURCE.replace(
            "def schema_provider(config_type):", "def schema_provider(config_type=None):")
        self._build(adapter_source=source)
        with self.assertRaisesRegex(AdapterContractError, "schema_provider"):
            self._load()

    def test_var_keyword_fails_closed(self) -> None:
        source = ADAPTER_SOURCE.replace(
            "def build_board_argv(resolved, side, frame):",
            "def build_board_argv(resolved, side, frame, **kwargs):")
        self._build(adapter_source=source)
        with self.assertRaisesRegex(AdapterContractError, "build_board_argv"):
            self._load()

    def test_var_positional_fails_closed(self) -> None:
        source = ADAPTER_SOURCE.replace(
            "def expand_arguments(resolved, frame):", "def expand_arguments(*args):")
        self._build(adapter_source=source)
        with self.assertRaisesRegex(AdapterContractError, "expand_arguments"):
            self._load()

    # --- 调用后返回校验 ---------------------------------------------------

    def test_schema_provider_wrong_return_type_fails_closed(self) -> None:
        source = ADAPTER_SOURCE.replace(
            "def schema_provider(config_type):", "def schema_provider(config_type):\n    return 3\n\n\ndef _schema_provider(config_type):")
        self._build(adapter_source=source)
        adapter = self._load()
        with self.assertRaises(AdapterContractError):
            adapter.schema_provider("dataset")

    def test_schema_path_outside_config_schema_fails_closed(self) -> None:
        source = ADAPTER_SOURCE.replace(
            'path = Path(__file__).resolve().parent / "config" / "schema" / (config_type + ".schema.yaml")',
            'path = Path(__file__).resolve().parent / "config" / "other.schema.yaml"')
        self._build(adapter_source=source,
                    extra_modules={"config/other.schema.yaml": "config_type: dataset\n"})
        adapter = self._load()
        with self.assertRaisesRegex(AdapterContractError, "config/schema"):
            adapter.schema_provider("dataset")

    def test_parse_output_wrong_return_type_fails_closed(self) -> None:
        source = ADAPTER_SOURCE.replace(
            "    return ParsedAppOutput(", "    return \"not-a-dataclass\" if True else ParsedAppOutput(")
        self._build(adapter_source=source)
        adapter = self._load()
        identity = FrameIdentity(
            app_id=APP_ID, dataset_id="ds", frame_id="f0", source_sha256="b" * 64,
            case="case-0", mode="provided", run_id="run-0", side="baseline")
        with self.assertRaises(AdapterContractError):
            adapter.parse_output(Path("out.jsonl"), identity)

    def test_parse_output_identity_mismatch_fails_closed(self) -> None:
        source = ADAPTER_SOURCE.replace(
            "            identity=identity,",
            "            identity=FrameIdentity(app_id='other', dataset_id='ds', frame_id='f0',\n"
            "                source_sha256='b' * 64, case='case-0', mode='provided',\n"
            "                run_id='run-0', side='baseline'),")
        self._build(adapter_source=source)
        adapter = self._load()
        identity = FrameIdentity(
            app_id=APP_ID, dataset_id="ds", frame_id="f0", source_sha256="b" * 64,
            case="case-0", mode="provided", run_id="run-0", side="baseline")
        with self.assertRaises(AdapterContractError):
            adapter.parse_output(Path("out.jsonl"), identity)

    def test_expand_arguments_empty_tuple_fails_closed(self) -> None:
        source = ADAPTER_SOURCE.replace(
            '    return ("--frame-id", str(frame["frame_id"]), config_schema.marker())',
            "    return ()")
        self._build(adapter_source=source)
        adapter = self._load()
        with self.assertRaises(AdapterContractError):
            adapter.expand_arguments(object(), {"frame_id": "f0"})

    def test_expand_arguments_newline_fails_closed(self) -> None:
        source = ADAPTER_SOURCE.replace(
            '    return ("--frame-id", str(frame["frame_id"]), config_schema.marker())',
            '    return ("--frame-id", "bad\\nvalue")')
        self._build(adapter_source=source)
        adapter = self._load()
        with self.assertRaises(AdapterContractError):
            adapter.expand_arguments(object(), {"frame_id": "f0"})

    def test_build_board_argv_invalid_side_fails_closed(self) -> None:
        self._build()
        adapter = self._load()
        with self.assertRaises(AdapterContractError):
            adapter.build_board_argv(object(), "sideways", {
                "frame_id": "f0", "source_sha256": "b" * 64})

    def test_compare_correctness_wrong_return_type_fails_closed(self) -> None:
        source = ADAPTER_SOURCE.replace(
            "    return CorrectnessReport(", "    return \"not-a-report\" if True else CorrectnessReport(")
        self._build(adapter_source=source)
        adapter = self._load()
        with self.assertRaises(AdapterContractError):
            adapter.compare_correctness(object(), object(), {})


class AdapterErrorMappingTests(unittest.TestCase):
    """adapter 错误必须映射到项目稳定错误类别。"""

    def test_contract_preflight_and_internal_map_to_stable_categories(self) -> None:
        self.assertEqual(
            adapter_error_category(AdapterContractError("bad")), "contract_error")
        self.assertEqual(
            adapter_error_category(AdapterPreflightError("missing input")), "preflight_error")
        self.assertEqual(adapter_error_category(AppRegistryError("bad")), "contract_error")
        self.assertEqual(adapter_error_category(ValueError("unexpected")), "internal_error")
        self.assertEqual(adapter_error_category(RuntimeError("unexpected")), "internal_error")

    def test_categories_match_the_project_exit_status_contract(self) -> None:
        self.assertEqual(EXIT_STATUSES["contract_error"], 2)
        self.assertEqual(EXIT_STATUSES["preflight_error"], 4)
        self.assertEqual(EXIT_STATUSES["internal_error"], 70)

    def test_preflight_is_not_a_contract_error_subclass(self) -> None:
        """错误映射依赖类型区分；preflight 不能同时是 contract error。"""

        self.assertFalse(issubclass(AdapterPreflightError, AdapterContractError))

    def test_adapter_preflight_error_propagates_unchanged(self) -> None:
        source = ADAPTER_SOURCE.replace(
            '    return ("--frame-id", str(frame["frame_id"]), config_schema.marker())',
            '    raise AdapterPreflightError("missing external data root")')
        source = source.replace(
            "from runner.app_registry import (",
            "from runner.app_registry import (\n    AdapterPreflightError,")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app = root / "apps" / APP_ID
            (app / "src").mkdir(parents=True)
            (app / "include").mkdir()
            (app / "tests").mkdir()
            (app / "config/schema").mkdir(parents=True)
            (app / "runtime").mkdir()
            (app / "src/main.cpp").write_text("// fixture\n", encoding="utf-8")
            (app / "include/public.h").write_text("// fixture\n", encoding="utf-8")
            (app / "tests/test.cpp").write_text("// fixture\n", encoding="utf-8")
            (app / "config/schema/dataset.schema.yaml").write_text(
                DATASET_SCHEMA, encoding="utf-8")
            (app / "config/schema/experiment.schema.yaml").write_text(
                EXPERIMENT_SCHEMA, encoding="utf-8")
            (app / "runtime/__init__.py").write_text(RUNTIME_INIT, encoding="utf-8")
            (app / "runtime/config_schema.py").write_text(
                RUNTIME_CONFIG_SCHEMA, encoding="utf-8")
            (app / "runtime_adapter.py").write_text(
                source.replace("__APP_ID__", APP_ID), encoding="utf-8")
            (app / "app.yaml").write_text(
                _descriptor(APP_ID), encoding="utf-8")
            sys.path.insert(0, str(root))
            self.addCleanup(lambda: sys.path.remove(str(root)))
            for name in list(sys.modules):
                if name == "apps" or name.startswith(f"apps.{APP_ID}"):
                    del sys.modules[name]
            adapter = load_runtime_adapter(root, APP_ID)
            with self.assertRaises(AdapterPreflightError):
                adapter.expand_arguments(object(), {"frame_id": "f0"})
            try:
                adapter.expand_arguments(object(), {"frame_id": "f0"})
            except AdapterPreflightError as error:
                self.assertEqual(adapter_error_category(error), "preflight_error")

    def test_real_repository_apps_load_their_runtime_adapters(self) -> None:
        """Phase 5B：两个真实应用都必须能加载 adapter 并通过 ABI 校验。"""

        for app_id in ("lidar_ground_cluster", "scan_odometry"):
            with self.subTest(app_id=app_id):
                adapter = load_runtime_adapter(ROOT, app_id)
                self.assertEqual(adapter.app_id, app_id)
                self.assertEqual(
                    adapter.module_name, f"pcl_e2e_app_{app_id}_runtime_adapter")
                for name in ("schema_provider", "expand_arguments", "parse_output",
                             "compare_correctness", "build_board_argv"):
                    self.assertTrue(callable(getattr(adapter, name)))


if __name__ == "__main__":
    unittest.main()
