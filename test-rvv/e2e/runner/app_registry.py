"""应用描述符（app descriptor）注册表与共享 RuntimeAdapter ABI。

本文件做什么：

1. 共享构建器、runner、evidence manifest 与板卡 harness 通过这里解析应用专属路径。此前
   `src/`、`include/`、`config/experiments` 和应用名被固定写死在多个模块里，新增第二个端到端
   应用时必须复制或改写这些位置。注册表把「应用叫什么、源码在哪、配置在哪」收敛为一个可校验的
   描述符文件 `apps/<app_id>/app.yaml`。
2. Phase 9B-6 使用 descriptor v4：adapter 固定从应用目录加载，不再递归声明或扫描运行时文件集合。
3. 同一文件定义共享 `RuntimeAdapter` ABI（运行时适配器接口）、五项 callable 的准确签名合同、
   失败关闭的 loader 以及 adapter 错误到项目稳定错误类别的映射。

读取规则：

- `app_id` 与 `binary_name` 必填且只允许小写字母、数字和下划线；
- 所有路径字段必须是相对 E2E 根的安全相对路径，禁止绝对路径、`..` 逃逸和符号链接；
- 未知应用、缺失字段、非法路径或空文件列表一律失败关闭，不静默回退到默认应用；
- 描述符内容参与应用层构建身份，因此修改描述符只使该应用 artifact（应用产物）及其证据
  失效，不改变共享 PCL profile。

loader 规则：

- adapter 路径固定由 app_id 派生为 apps/<app_id>/runtime_adapter.py，不在 YAML 中重复配置；
- 使用 `importlib.util.spec_from_file_location` 以唯一模块名
  pcl_e2e_app_<app_id>_runtime_adapter 加载，只动态加载 adapter 这一个文件；
- 不对应用 Python 文件执行静态导入审计；Python 正常导入负责解析 adapter 所需的 app-local 模块；
- 五项 callable 的参数名称、顺序和数量精确匹配，不接受默认参数、`*args` 或 `**kwargs`；
- schema_provider 返回的 schema 必须是应用 config/schema 下的普通文件；
- 每次调用后校验返回 dataclass、字段类型、枚举、输入身份、有限数值和 identity 一致性。

错误映射：`AdapterContractError` 与 `AppRegistryError` 映射到 `contract_error`；
`AdapterPreflightError`（缺少声明的外部数据根或输入文件）映射到 `preflight_error`；
其它未预期异常映射到 `internal_error`。本模块不执行外部命令。
"""

from __future__ import annotations

from dataclasses import dataclass
import importlib.util as _importlib_util
import inspect
import math
from pathlib import Path
import re
from types import MappingProxyType
from typing import Any, Callable, Mapping

import yaml


DEFAULT_APP_ID = "lidar_ground_cluster"
APP_ROOT_RELATIVE = "apps"
DESCRIPTOR_NAME = "app.yaml"
ADAPTER_NAME = "runtime_adapter.py"
SCHEMA_VERSION = 4
_SCHEMA_DIRECTORY = "config/schema"

_IDENTIFIER = re.compile(r"[a-z][a-z0-9_]*")
_HEX64 = re.compile(r"[0-9a-f]{64}")
# `mode` 是**应用业务模式**，由各应用 adapter 自校自己的模式域，共享 ABI 只要求它非空：
# ScanOdometry 使用 provided|pcl_icp，GroundCluster 使用 synthetic_pcd|semantickitti。
# 共享 ABI 刻意不携带任何应用专属枚举。
_SIDES = ("baseline", "candidate", "input")
_BOARD_SIDES = ("baseline", "candidate")
_TIMING_MODES = ("correctness", "performance")

_BASE_REQUIRED_FIELDS = (
    "schema_version", "app_id", "binary_name", "source_dir", "sources",
    "include_dirs", "app_test_source", "dataset_config_dir",
    "experiment_config_dir", "fixture_dir", "required_pcl_modules",
)
_V4_ALLOWED_FIELDS = frozenset(_BASE_REQUIRED_FIELDS)

# 五项 callable 的准确参数名称与顺序。loader 不接受默认参数、`*args` 或 `**kwargs`。
EXPECTED_ADAPTER_SIGNATURES: Mapping[str, tuple[str, ...]] = MappingProxyType({
    "schema_provider": ("config_type",),
    "expand_arguments": ("resolved", "frame"),
    "parse_output": ("path", "identity"),
    "compare_correctness": ("baseline", "candidate", "thresholds"),
    "build_board_argv": ("resolved", "side", "frame"),
})
ADAPTER_CALLABLE_NAMES = tuple(EXPECTED_ADAPTER_SIGNATURES)


class AppRegistryError(ValueError):
    """描述符缺失、字段非法或路径逃逸时失败关闭。"""


class AdapterContractError(ValueError):
    """adapter 路径、导出、签名或返回形状违反共享 ABI 时失败关闭。"""


class AdapterPreflightError(RuntimeError):
    """缺少声明的外部数据根或输入文件。

    它是运行环境缺失，不是 adapter 合同错误；CLI 必须把它映射到 `preflight_error`
    而不是 `contract_error`。刻意不继承 `AdapterContractError`，避免错误映射被类型层次绕过。
    """


# --------------------------------------------------------------------------------------
# 共享 ABI dataclass
# --------------------------------------------------------------------------------------


def _require_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise AdapterContractError(f"{name} must be a non-empty string")
    return value


def _require_hex64(value: Any, name: str) -> str:
    if not isinstance(value, str) or _HEX64.fullmatch(value) is None:
        raise AdapterContractError(f"{name} must be 64 lowercase hex characters")
    return value


def _require_enum(value: Any, choices: tuple[str, ...], name: str) -> str:
    if not isinstance(value, str) or value not in choices:
        raise AdapterContractError(f"{name} must be one of {', '.join(choices)}")
    return value


def _require_finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AdapterContractError(f"{name} must be a finite number")
    result = float(value)
    if not math.isfinite(result) or result < 0.0:
        raise AdapterContractError(f"{name} must be a finite non-negative number")
    return result


@dataclass(frozen=True)
class FrameIdentity:
    """一条 frame 执行记录的应用身份。

    `mode` 是**应用业务模式**：共享 ABI 只要求它非空，具体模式域由各应用 adapter 自校
    （ScanOdometry 为 `provided|pcl_icp`，GroundCluster 为 `synthetic_pcd|semantickitti`）。
    `side` 是 A/B 侧（`baseline|candidate|input`），`run_id` 是本次运行标识。
    """

    app_id: str
    dataset_id: str
    frame_id: str
    source_sha256: str
    case: str
    mode: str
    run_id: str
    side: str

    def __post_init__(self) -> None:
        _require_str(self.app_id, "identity.app_id")
        _require_str(self.dataset_id, "identity.dataset_id")
        _require_str(self.frame_id, "identity.frame_id")
        _require_hex64(self.source_sha256, "identity.source_sha256")
        _require_str(self.case, "identity.case")
        _require_str(self.mode, "identity.mode")
        _require_str(self.run_id, "identity.run_id")
        _require_enum(self.side, _SIDES, "identity.side")


@dataclass(frozen=True)
class CommonFrameEnvelope:
    """跨应用公共执行信封；业务字段只能放在 app payload。"""

    schema_version: int
    identity: FrameIdentity
    status: str
    error_code: str
    error_message: str
    timing_mode: str
    full_e2e_ms: float | None

    def __post_init__(self) -> None:
        if self.schema_version != 2:
            raise AdapterContractError("envelope.schema_version must be 2")
        if not isinstance(self.identity, FrameIdentity):
            raise AdapterContractError("envelope.identity must be a FrameIdentity")
        _require_enum(self.status, ("success", "error"), "envelope.status")
        _require_enum(self.timing_mode, _TIMING_MODES, "envelope.timing_mode")
        if not isinstance(self.error_code, str) or not isinstance(self.error_message, str):
            raise AdapterContractError("envelope error code and message must be strings")
        if self.status == "success":
            if self.error_code != "none" or self.error_message:
                raise AdapterContractError("success envelope requires an empty none error")
            _require_finite(self.full_e2e_ms, "envelope.full_e2e_ms")
        else:
            if not self.error_code or self.error_code == "none" or not self.error_message:
                raise AdapterContractError("error envelope requires a non-empty error")
            if self.full_e2e_ms is not None:
                raise AdapterContractError("error envelope requires null full_e2e_ms")


@dataclass(frozen=True)
class ParsedAppOutput:
    """adapter 解析出的一条输出：公共信封 + 只读 app payload。"""

    envelope: CommonFrameEnvelope
    app_payload: Mapping[str, Any]

    def __post_init__(self) -> None:
        if not isinstance(self.envelope, CommonFrameEnvelope):
            raise AdapterContractError("parsed output envelope must be a CommonFrameEnvelope")
        if not isinstance(self.app_payload, Mapping):
            raise AdapterContractError("parsed output app_payload must be a mapping")
        object.__setattr__(
            self, "app_payload", MappingProxyType(dict(self.app_payload)))


@dataclass(frozen=True)
class BoardInvocation:
    """板卡部署所需的 argv 与身份；`argv` 不含 NUL/newline。"""

    argv: tuple[str, ...]
    identity: FrameIdentity

    def __post_init__(self) -> None:
        if not isinstance(self.argv, tuple) or not self.argv:
            raise AdapterContractError("board invocation argv must be a non-empty tuple")
        for item in self.argv:
            if not isinstance(item, str) or not item:
                raise AdapterContractError("board invocation argv items must be non-empty strings")
            if "\x00" in item or "\n" in item or "\r" in item:
                raise AdapterContractError("board invocation argv items must not contain NUL/newline")
        if not isinstance(self.identity, FrameIdentity):
            raise AdapterContractError("board invocation identity must be a FrameIdentity")


@dataclass(frozen=True)
class SchemaContract:
    """一个应用 schema 的路径、内容身份与语义校验器。"""

    config_type: str
    schema_path: Path
    schema_sha256: str
    semantic_validator: Callable[..., Any]
    # 可选的跨配置语义校验器。它仍由 app-local adapter 提供；共享层只负责在
    # dataset/experiment 已分别通过 schema 后调用，不解释任何算法字段。
    resolved_validator: Callable[..., Any] | None = None

    def __post_init__(self) -> None:
        _require_str(self.config_type, "schema contract config_type")
        if not isinstance(self.schema_path, Path):
            raise AdapterContractError("schema contract schema_path must be a Path")
        _require_hex64(self.schema_sha256, "schema contract schema_sha256")
        if not callable(self.semantic_validator):
            raise AdapterContractError("schema contract semantic_validator must be callable")
        if self.resolved_validator is not None and not callable(self.resolved_validator):
            raise AdapterContractError("schema contract resolved_validator must be callable")


@dataclass(frozen=True)
class RuntimeAdapter:
    """一个已加载并校验过的应用 runtime adapter。

    字段里的五项 callable 是 loader 包装后的版本：每次调用都会重新校验返回形状，
    因此共享消费者可以直接调用而不必自行重复检查。
    """

    app_id: str
    module_name: str
    module_origin: str
    schema_provider: Callable[..., Any]
    expand_arguments: Callable[..., Any]
    parse_output: Callable[..., Any]
    compare_correctness: Callable[..., Any]
    build_board_argv: Callable[..., Any]

    def callables(self) -> tuple[Callable[..., Any], ...]:
        """按 ABI 声明顺序返回五项 callable，便于测试与消费者枚举。"""

        return tuple(getattr(self, name) for name in ADAPTER_CALLABLE_NAMES)


def adapter_error_category(error: BaseException) -> str:
    """把 adapter 相关异常映射到项目稳定错误类别。

    映射规则保持稳定：
    `AdapterPreflightError` -> `preflight_error`；
    `AdapterContractError` / `AppRegistryError` -> `contract_error`；
    其它未预期异常 -> `internal_error`，不得误报为外部命令失败。
    """

    if isinstance(error, AdapterPreflightError):
        return "preflight_error"
    if isinstance(error, (AdapterContractError, AppRegistryError)):
        return "contract_error"
    return "internal_error"


# --------------------------------------------------------------------------------------
# 描述符
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class AppDescriptor:
    """一个应用的自有路径与构建输入。"""

    app_id: str
    binary_name: str
    source_dir: str
    sources: tuple[str, ...]
    include_dirs: tuple[str, ...]
    app_test_source: str
    dataset_config_dir: str
    experiment_config_dir: str
    fixture_dir: str
    required_pcl_modules: tuple[str, ...]
    schema_version: int = SCHEMA_VERSION

    def source_paths(self, e2e_root: Path) -> tuple[Path, ...]:
        """返回参与编译的源文件绝对路径，按描述符声明顺序。"""

        return tuple(Path(e2e_root) / self.source_dir / name for name in self.sources)

    def include_paths(self, e2e_root: Path) -> tuple[Path, ...]:
        """返回应用头文件根绝对路径。"""

        return tuple(Path(e2e_root) / item for item in self.include_dirs)

    def app_test_path(self, e2e_root: Path) -> Path:
        return Path(e2e_root) / self.app_test_source

    def dataset_config_path(self, e2e_root: Path) -> Path:
        return Path(e2e_root) / self.dataset_config_dir

    def experiment_config_path(self, e2e_root: Path) -> Path:
        return Path(e2e_root) / self.experiment_config_dir

    def fixture_path(self, e2e_root: Path) -> Path:
        return Path(e2e_root) / self.fixture_dir

    def app_root(self, e2e_root: Path) -> Path:
        """返回选中应用的目录，路径由已校验的 `app_id` 派生。"""

        return Path(e2e_root).resolve() / APP_ROOT_RELATIVE / self.app_id

    def runtime_adapter_path(self, e2e_root: Path) -> Path:
        """返回 adapter 路径；固定为 `apps/<app_id>/runtime_adapter.py`。"""

        return self.app_root(e2e_root) / ADAPTER_NAME

def descriptor_path(e2e_root: Path, app_id: str = DEFAULT_APP_ID) -> Path:
    app_id = _identifier(app_id, "app_id")
    return Path(e2e_root) / APP_ROOT_RELATIVE / app_id / DESCRIPTOR_NAME


def list_app_ids(e2e_root: Path) -> tuple[str, ...]:
    """列出已注册应用。

    只有计划、尚未实现的应用目录（没有 `src/`）可以暂时没有描述符；一旦目录里出现源码，
    缺少 `app.yaml` 就是错误，避免一个真实应用被静默忽略。
    """

    root = Path(e2e_root) / APP_ROOT_RELATIVE
    if not root.is_dir():
        raise AppRegistryError(f"application root does not exist: {root}")
    found = []
    for child in sorted(root.iterdir()):
        if not child.is_dir():
            continue
        if (child / DESCRIPTOR_NAME).is_file():
            found.append(child.name)
            continue
        if (child / "src").is_dir():
            raise AppRegistryError(f"application directory has no {DESCRIPTOR_NAME}: {child}")
    if not found:
        raise AppRegistryError(f"no registered application under {root}")
    return tuple(found)


def _load_yaml(path: Path) -> Mapping[str, Any]:
    try:
        payload = yaml.safe_load(path.read_bytes())
    except yaml.YAMLError as error:
        raise AppRegistryError(f"cannot parse app descriptor {path}: {error}") from error
    if not isinstance(payload, Mapping):
        raise AppRegistryError(f"app descriptor must be a mapping: {path}")
    return payload


def _identifier(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise AppRegistryError(
            f"{field} must be a lowercase identifier matching [a-z][a-z0-9_]*, not {value!r}")
    return value


def _safe_relative(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise AppRegistryError(f"{field} must be a non-empty string")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts:
        raise AppRegistryError(f"{field} must be a safe relative path, not {value!r}")
    return value


def load_app(e2e_root: Path, app_id: str | None = None) -> AppDescriptor:
    """加载并校验一个应用描述符；任何异常都失败关闭。"""

    e2e_root = Path(e2e_root).resolve()
    selected = _identifier(app_id or DEFAULT_APP_ID, "app_id")
    available = list_app_ids(e2e_root)
    if selected not in available:
        raise AppRegistryError(
            f"unknown app_id {selected!r}; registered: {', '.join(available)}")
    path = descriptor_path(e2e_root, selected)
    raw = _load_yaml(path)

    version = raw.get("schema_version")
    if version != SCHEMA_VERSION:
        raise AppRegistryError(
            f"app descriptor schema_version must be {SCHEMA_VERSION}, not {version!r}")
    missing = [name for name in _BASE_REQUIRED_FIELDS if name not in raw]
    if missing:
        raise AppRegistryError(f"app descriptor {path} is missing fields: {', '.join(missing)}")
    unknown = sorted(set(raw) - set(_V4_ALLOWED_FIELDS))
    if unknown:
        raise AppRegistryError(f"app descriptor {path} has unknown fields: {', '.join(unknown)}")
    if raw["app_id"] != selected:
        raise AppRegistryError(
            f"app descriptor app_id {raw['app_id']!r} does not match directory {selected!r}")
    binary_name = _identifier(raw["binary_name"], "binary_name")
    source_dir = _safe_relative(raw["source_dir"], "source_dir")
    sources = raw["sources"]
    if (not isinstance(sources, list) or not sources
            or not all(isinstance(item, str) and item and ".." not in Path(item).parts
                       and not Path(item).is_absolute() for item in sources)):
        raise AppRegistryError("sources must be a non-empty list of safe relative paths")
    include_dirs = raw["include_dirs"]
    if (not isinstance(include_dirs, list) or not include_dirs
            or not all(isinstance(item, str) for item in include_dirs)):
        raise AppRegistryError("include_dirs must be a non-empty list of paths")
    required_modules = raw["required_pcl_modules"]
    if (not isinstance(required_modules, list) or not required_modules or
            len(required_modules) != len(set(required_modules)) or
            not all(isinstance(item, str) and re.fullmatch(r"[a-z0-9][a-z0-9_]*", item)
                    for item in required_modules)):
        raise AppRegistryError("required_pcl_modules must be a non-empty unique module list")
    from scripts.pcl_module_set import MODULE_DEPENDENCIES
    unknown = sorted(set(required_modules) - set(MODULE_DEPENDENCIES))
    if unknown:
        raise AppRegistryError("required_pcl_modules contains unknown modules: " + ", ".join(unknown))
    selected_modules = set(required_modules)
    missing = sorted({dependency for module in required_modules
                      for dependency in MODULE_DEPENDENCIES[module]
                      if dependency not in selected_modules})
    if missing:
        raise AppRegistryError(
            "required_pcl_modules dependency closure is incomplete: " + ", ".join(missing))

    return AppDescriptor(
        app_id=selected,
        binary_name=binary_name,
        source_dir=source_dir,
        sources=tuple(sources),
        include_dirs=tuple(_safe_relative(item, "include_dirs") for item in include_dirs),
        app_test_source=_safe_relative(raw["app_test_source"], "app_test_source"),
        dataset_config_dir=_safe_relative(raw["dataset_config_dir"], "dataset_config_dir"),
        experiment_config_dir=_safe_relative(raw["experiment_config_dir"], "experiment_config_dir"),
        fixture_dir=_safe_relative(raw["fixture_dir"], "fixture_dir"),
        required_pcl_modules=tuple(sorted(required_modules)),
        schema_version=int(version),
    )


# --------------------------------------------------------------------------------------
# adapter loader
# --------------------------------------------------------------------------------------


# 以模块级别名暴露，便于合同测试在不改动真实 importlib 的前提下注入 origin 不一致等场景。
_spec_from_file_location = _importlib_util.spec_from_file_location
_module_from_spec = _importlib_util.module_from_spec


def adapter_module_name(app_id: str) -> str:
    """adapter 的动态模块名，按应用唯一，避免跨应用命名空间碰撞。"""

    return f"pcl_e2e_app_{_identifier(app_id, 'app_id')}_runtime_adapter"


def _validate_signature(name: str, function: Any, app_id: str) -> None:
    if not callable(function):
        raise AdapterContractError(
            f"runtime adapter for {app_id} must export a callable {name}")
    expected = EXPECTED_ADAPTER_SIGNATURES[name]
    try:
        signature = inspect.signature(function)
    except (TypeError, ValueError) as error:
        raise AdapterContractError(
            f"runtime adapter for {app_id} has an uninspectable {name}: {error}") from error
    parameters = list(signature.parameters.values())
    if len(parameters) != len(expected):
        raise AdapterContractError(
            f"runtime adapter for {app_id} {name} must take exactly "
            f"{len(expected)} parameters {expected}, not {len(parameters)}")
    for parameter, expected_name in zip(parameters, expected):
        if parameter.name != expected_name:
            raise AdapterContractError(
                f"runtime adapter for {app_id} {name} parameter order must be {expected}, "
                f"not {tuple(item.name for item in parameters)}")
        if parameter.kind is not inspect.Parameter.POSITIONAL_OR_KEYWORD:
            raise AdapterContractError(
                f"runtime adapter for {app_id} {name} parameter {expected_name} must be a "
                "plain positional-or-keyword parameter")
        if parameter.default is not inspect.Parameter.empty:
            raise AdapterContractError(
                f"runtime adapter for {app_id} {name} must not declare default arguments")


def _validate_schema_contract(
    contract: Any, app_id: str, app_dir: Path,
) -> SchemaContract:
    if not isinstance(contract, SchemaContract):
        raise AdapterContractError(
            f"schema_provider for {app_id} must return a SchemaContract")
    target = contract.schema_path
    resolved_root = app_dir.resolve()
    if target.is_symlink():
        raise AdapterContractError(
            f"schema_provider for {app_id} must not point at a symlink")
    if not target.is_file():
        raise AdapterContractError(
            f"schema_provider for {app_id} must point at a regular file")
    schema_dir = app_dir / _SCHEMA_DIRECTORY
    if schema_dir.is_symlink() or not schema_dir.is_dir():
        raise AdapterContractError(
            f"schema directory for {app_id} must be a real directory")
    resolved = target.resolve()
    resolved_schema_dir = schema_dir.resolve()
    if (resolved_root not in resolved.parents or
            resolved.parent != resolved_schema_dir):
        raise AdapterContractError(
            f"schema_provider for {app_id} schema path must be inside config/schema")
    return contract


def _validate_arguments(value: Any, app_id: str, name: str) -> tuple[str, ...]:
    if not isinstance(value, tuple) or not value:
        raise AdapterContractError(f"{name} for {app_id} must return a non-empty tuple")
    for item in value:
        if not isinstance(item, str) or not item:
            raise AdapterContractError(
                f"{name} for {app_id} must return non-empty string arguments")
        if "\x00" in item or "\n" in item or "\r" in item:
            raise AdapterContractError(
                f"{name} for {app_id} arguments must not contain NUL/newline")
    return value


def _validate_parsed_output(
    value: Any, identity: FrameIdentity, app_id: str,
) -> ParsedAppOutput:
    if not isinstance(value, ParsedAppOutput):
        raise AdapterContractError(
            f"parse_output for {app_id} must return a ParsedAppOutput")
    if value.envelope.identity != identity:
        raise AdapterContractError(
            f"parse_output for {app_id} envelope identity must equal the requested identity")
    return value


def _wrap_schema_provider(raw, app_id, app_dir):
    def schema_provider(config_type):
        if not isinstance(config_type, str) or not config_type:
            raise AdapterContractError(
                f"schema_provider for {app_id} requires a non-empty config_type")
        return _validate_schema_contract(raw(config_type), app_id, app_dir)

    return schema_provider


def _wrap_expand_arguments(raw, app_id):
    def expand_arguments(resolved, frame):
        return _validate_arguments(raw(resolved, frame), app_id, "expand_arguments")

    return expand_arguments


def _wrap_parse_output(raw, app_id):
    def parse_output(path, identity):
        if not isinstance(identity, FrameIdentity):
            raise AdapterContractError(
                f"parse_output for {app_id} requires a FrameIdentity")
        return _validate_parsed_output(raw(path, identity), identity, app_id)

    return parse_output


def _wrap_compare_correctness(raw, app_id):
    def compare_correctness(baseline, candidate, thresholds):
        value = raw(baseline, candidate, thresholds)
        # 只在这里做类型校验，避免把 runner.models 的导入成本带到模块加载期。
        from .models import CorrectnessReport
        if not isinstance(value, CorrectnessReport):
            raise AdapterContractError(
                f"compare_correctness for {app_id} must return a CorrectnessReport")
        return value

    return compare_correctness


def _wrap_build_board_argv(raw, app_id):
    def build_board_argv(resolved, side, frame):
        if side not in _BOARD_SIDES:
            raise AdapterContractError(
                f"build_board_argv for {app_id} side must be one of {', '.join(_BOARD_SIDES)}")
        value = raw(resolved, side, frame)
        if not isinstance(value, BoardInvocation):
            raise AdapterContractError(
                f"build_board_argv for {app_id} must return a BoardInvocation")
        return value

    return build_board_argv


def load_runtime_adapter(e2e_root: Path, app_id: str | None = None) -> RuntimeAdapter:
    """加载并校验一个应用的 runtime_adapter.py，返回冻结的 RuntimeAdapter。

    adapter 固定从选中的应用目录加载；其 app-local 依赖由正常 Python 导入解析。
    """

    e2e_root = Path(e2e_root).resolve()
    app = load_app(e2e_root, app_id)
    app_dir = app.app_root(e2e_root)
    path = app.runtime_adapter_path(e2e_root)
    if path.is_symlink():
        raise AdapterContractError(f"runtime adapter must not be a symlink: {path}")
    if not path.is_file():
        raise AdapterContractError(f"runtime adapter is not a regular file: {path}")
    if path.resolve().parent != app_dir.resolve():
        raise AdapterContractError(
            f"runtime adapter must live directly in the application directory: {path}")

    module_name = adapter_module_name(app.app_id)
    resolved_path = path.resolve()
    spec = _spec_from_file_location(module_name, str(path))
    if spec is None or spec.loader is None:
        raise AdapterContractError(
            f"cannot build an import spec for the runtime adapter of {app.app_id}")
    if spec.origin is None or Path(spec.origin).resolve() != resolved_path:
        raise AdapterContractError(
            f"runtime adapter origin mismatch for {app.app_id}: "
            f"{spec.origin!r} != {str(resolved_path)!r}")
    module = _module_from_spec(spec)
    if module is None or module.__name__ != module_name:
        raise AdapterContractError(
            f"cannot create the runtime adapter module for {app.app_id}")
    try:
        spec.loader.exec_module(module)
    except AdapterPreflightError:
        raise
    except (AdapterContractError, AppRegistryError):
        raise
    except Exception as error:  # noqa: BLE001 - 加载期任何异常都按合同错误失败关闭
        raise AdapterContractError(
            f"cannot import the runtime adapter for {app.app_id}: {error}") from error

    for name in ADAPTER_CALLABLE_NAMES:
        _validate_signature(name, getattr(module, name, None), app.app_id)

    return RuntimeAdapter(
        app_id=app.app_id,
        module_name=module_name,
        module_origin=str(path),
        schema_provider=_wrap_schema_provider(
            module.schema_provider, app.app_id, app_dir),
        expand_arguments=_wrap_expand_arguments(module.expand_arguments, app.app_id),
        parse_output=_wrap_parse_output(module.parse_output, app.app_id),
        compare_correctness=_wrap_compare_correctness(module.compare_correctness, app.app_id),
        build_board_argv=_wrap_build_board_argv(module.build_board_argv, app.app_id),
    )
