"""加载、校验并解析 LiDAR 端到端实验配置。

所有 YAML（结构化配置格式）都通过 ``yaml.safe_load`` 读取。公共配置只展开
环境变量名称，不读取变量值；本机路径和板卡身份由后续执行层在运行时注入。
"""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
import os
from pathlib import Path
from typing import Any, Iterable, Mapping

from jsonschema import Draft202012Validator
import yaml

from .app_registry import DEFAULT_APP_ID, RuntimeAdapter, load_runtime_adapter
from .models import ResolvedConfig, TruthAvailability, TruthCapability


_SHARED_SCHEMA_FILES = {
    "build": "build.schema.yaml",
    "board": "board.schema.yaml",
}
_CONFIG_TYPES = frozenset(("dataset", "experiment", "build", "board"))
_DIRECTORY_TYPES = {
    "datasets": "dataset",
    "experiments": "experiment",
    "builds": "build",
    "boards": "board",
}
_EXPERIMENT_DEFAULTS = {
    "timing": {"full_e2e": True, "compute_only": True},
    "quality_report": True,
    "output_mode": "correctness",
}


def select_experiment_frames(
    resolved: ResolvedConfig,
    frames: Iterable[Mapping[str, Any]],
) -> tuple[Mapping[str, Any], ...]:
    """按 resolved experiment 的 mode/case 合同选择 manifest 帧。

    混合 manifest 可以承载多个实验 mode；带 mode 的 manifest 必须由实验显式选择一个同名
    mode。随后，若 experiment 声明了 evidence.qemu_cases，则只保留具有同名 case_tags 的帧。
    没有 mode 字段且没有 qemu_cases 的既有应用 manifest 保持原有全量语义。
    """

    available = tuple(frames)
    if not available:
        raise ValueError("frame manifest must contain at least one frame")
    has_mode_fields = any(
        isinstance(frame, Mapping) and "mode" in frame for frame in available)
    selected = available
    if has_mode_fields:
        mode = resolved.experiment.get("mode")
        if not isinstance(mode, str) or not mode:
            raise ValueError("experiment mode is required for a mode-partitioned frame manifest")
        if any(not isinstance(frame, Mapping) or not isinstance(frame.get("mode"), str)
               for frame in available):
            raise ValueError(
                "mode-partitioned frame manifest must provide a string mode for every frame")
        selected = tuple(frame for frame in available if frame["mode"] == mode)
        if not selected:
            raise ValueError(f"experiment mode {mode!r} has no frame in the manifest")

    evidence = resolved.experiment.get("evidence", {})
    cases = evidence.get("qemu_cases") if isinstance(evidence, Mapping) else None
    if cases is None:
        return selected
    if (not isinstance(cases, (list, tuple)) or not cases or
            not all(isinstance(case, str) and case for case in cases) or
            len(set(cases)) != len(cases)):
        raise ValueError("experiment.evidence.qemu_cases must be a non-empty unique string list")
    wanted = set(cases)
    selected_by_case = []
    found: set[str] = set()
    for frame in selected:
        tags = frame.get("case_tags") if isinstance(frame, Mapping) else None
        if not isinstance(tags, (list, tuple)) or len(tags) != 1 or tags[0] not in wanted:
            continue
        selected_by_case.append(frame)
        found.add(str(tags[0]))
    if found != wanted:
        raise ValueError(
            "experiment.evidence.qemu_cases do not match selected frame manifest cases: "
            f"missing={sorted(wanted - found)}")
    return tuple(selected_by_case)


def _app_id_for_path(path: Path, app_id: str | None = None) -> str:
    """从调用方显式值或 ``apps/<app_id>`` 路径推导应用身份。"""

    if app_id:
        return app_id
    parts = path.resolve().parts
    try:
        return parts[parts.index("apps") + 1]
    except (ValueError, IndexError):
        return os.environ.get("PCL_E2E_APP_ID", DEFAULT_APP_ID)


def _adapter_for_path(path: Path, app_id: str | None = None) -> tuple[str, RuntimeAdapter]:
    resolved_app_id = _app_id_for_path(path, app_id)
    e2e_root = Path(__file__).resolve().parents[1]
    return resolved_app_id, load_runtime_adapter(e2e_root, resolved_app_id)


def _safe_yaml_mapping(path: Path) -> dict[str, Any]:
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ValueError(f"cannot read config {path}: {error}") from error
    except yaml.YAMLError as error:
        raise ValueError(f"cannot parse YAML config {path}: {error}") from error
    if not isinstance(loaded, dict):
        raise ValueError(f"config top level must be an object: {path}")
    _reject_non_finite(loaded, path)
    return loaded


def _reject_non_finite(value: object, path: Path, location: str = "$") -> None:
    """拒绝 YAML 浮点特殊值，避免非标准 JSON 和不可比较阈值进入运行。"""

    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"config contains a non-finite number {location}: {path}")
    if isinstance(value, Mapping):
        for key, child in value.items():
            _reject_non_finite(child, path, f"{location}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            _reject_non_finite(child, path, f"{location}[{index}]")


def _schema_path(config_path: Path, config_type: str, app_id: str | None = None) -> Path:
    """定位配置 schema。

    应用专属的 dataset/experiment schema 只能由选中 RuntimeAdapter 提供；共享 schema
    目录仅承载 build/board 配置 schema，不能作为 app runtime fallback。
    """

    if config_type in {"dataset", "experiment"}:
        _, adapter = _adapter_for_path(config_path, app_id)
        return adapter.schema_provider(config_type).schema_path
    name = _SHARED_SCHEMA_FILES[config_type]
    candidate = Path(__file__).resolve().parents[1] / "config" / "schema" / name
    if candidate.is_file():
        return candidate
    raise ValueError(f"missing {config_type} schema: {candidate}")


def load_config(path: Path, *, app_id: str | None = None) -> dict[str, Any]:
    """安全加载一个配置文件，并按其 ``config_type`` 执行字段校验。"""

    path = Path(path)
    config = _safe_yaml_mapping(path)
    config_type = config.get("config_type")
    if config_type not in _CONFIG_TYPES:
        raise ValueError(f"unknown or missing config_type: {config_type!r}")
    expected_type = _DIRECTORY_TYPES.get(path.parent.name)
    if expected_type is None or config_type != expected_type:
        raise ValueError(
            f"config_type {config_type!r} is inconsistent with directory {path.parent.name!r}"
        )
    resolved_app_id, adapter = _adapter_for_path(path, app_id)
    contract = (adapter.schema_provider(config_type)
                if config_type in {"dataset", "experiment"}
                else None)
    schema = _safe_yaml_mapping(_schema_path(path, config_type, resolved_app_id))
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(config)
    if contract is not None:
        try:
            contract.semantic_validator(config, path)
        except Exception as error:  # noqa: BLE001 - stable config boundary
            raise ValueError(str(error)) from error
    return config


def _canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _truth_capability(value: Mapping[str, str]) -> TruthCapability:
    return TruthCapability(
        semantic=TruthAvailability(value["semantic"]),
        instance=TruthAvailability(value["instance"]),
    )


def _truth_capability_from_config(value: Mapping[str, Any]) -> TruthCapability:
    """读取跨应用公共 truth 能力，不解释应用算法字段。"""

    declared = value.get("truth")
    if isinstance(declared, Mapping) and "semantic" in declared and "instance" in declared:
        return _truth_capability(declared)
    available = value.get("truth_available")
    if isinstance(available, bool):
        return TruthCapability(
            TruthAvailability.REQUIRED if available else TruthAvailability.ABSENT,
            TruthAvailability.ABSENT,
        )
    raise ValueError("config does not declare a truth capability")


def _declared_env_vars(values: Iterable[object]) -> tuple[str, ...]:
    found: set[str] = set()

    def visit(value: object, key: str | None = None) -> None:
        if isinstance(value, Mapping):
            for child_key, child_value in value.items():
                visit(child_value, str(child_key))
        elif isinstance(value, (list, tuple)):
            for child in value:
                visit(child, key)
        elif key is not None and key.endswith("_env_var") and isinstance(value, str):
            found.add(value)

    for value in values:
        visit(value)
    return tuple(sorted(found))


def _resolve_config_reference(config_root: Path, reference: str) -> Path:
    """解析 schema 已校验的仓库相对引用，并再次限制其配置根目录。"""

    root = config_root.resolve()
    candidate = (root / reference).resolve()
    if candidate == root or root not in candidate.parents:
        raise ValueError(f"config reference escapes the config root: {reference}")
    return candidate


def resolve_experiment(
    experiment_path: Path,
    build_path: Path,
    board_path: Path | None,
    *,
    app_id: str | None = None,
) -> ResolvedConfig:
    """展开实验的数据集引用、固定默认值和环境变量名称。"""

    experiment_path = Path(experiment_path)
    resolved_app_id, adapter = _adapter_for_path(experiment_path, app_id)
    experiment = deepcopy(load_config(experiment_path, app_id=resolved_app_id))
    for key, value in _EXPERIMENT_DEFAULTS.items():
        experiment.setdefault(key, deepcopy(value))

    config_root = experiment_path.parent.parent
    dataset_path = _resolve_config_reference(config_root, experiment["dataset_config"])
    dataset = deepcopy(load_config(dataset_path, app_id=resolved_app_id))
    build = deepcopy(load_config(Path(build_path), app_id=resolved_app_id))
    board = (deepcopy(load_config(Path(board_path), app_id=resolved_app_id))
             if board_path is not None else None)

    experiment_contract = adapter.schema_provider("experiment")
    if experiment_contract.resolved_validator is not None:
        try:
            experiment_contract.resolved_validator(experiment, dataset)
        except Exception as error:  # noqa: BLE001 - app-local pair contract
            raise ValueError(str(error)) from error

    dataset_truth = _truth_capability_from_config(dataset)
    experiment_truth = (
        _truth_capability_from_config(experiment)
        if "truth" in experiment or "truth_available" in experiment
        else dataset_truth
    )
    if experiment_truth != dataset_truth:
        raise ValueError(
            "experiment truth is inconsistent with dataset truth; the experiment cannot rewrite dataset capability"
        )

    schema_sha256 = {
        name: adapter.schema_provider(name).schema_sha256
        for name in ("dataset", "experiment")
    }

    declared_env_vars = _declared_env_vars((dataset, build, board))
    hash_payload = {
        "experiment": experiment,
        "dataset": dataset,
        "build": build,
        "board": board,
        "truth": experiment_truth.to_dict(),
        "input_manifest_sha256": dataset["input_manifest_sha256"],
        "schema_sha256": schema_sha256,
        "declared_environment_variables": list(declared_env_vars),
    }
    config_sha256 = hashlib.sha256(_canonical_bytes(hash_payload)).hexdigest()

    return ResolvedConfig(
        experiment=experiment,
        dataset=dataset,
        build=build,
        board=board,
        truth=experiment_truth,
        input_manifest_sha256=dataset["input_manifest_sha256"],
        config_sha256=config_sha256,
        declared_environment_variables=declared_env_vars,
        app_id=resolved_app_id,
        schema_sha256=schema_sha256,
    )
