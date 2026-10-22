"""dataset/experiment schema、字段登记与合同 bundle 加载。

本文件做什么：用 Draft 2020-12 JSON Schema（JSON 模式规范）加跨字段语义校验 dataset 与
experiment 配置，并校验 ``field-consumers.yaml`` 的逐叶字段登记；``load_contract_bundle``
把 YAML 配置、字段登记和 dataset 声明的真实 frame manifest 闭合成一个入口，避免调用方
只校验 YAML 却遗漏清单路径、声明摘要与组合身份；真实输入字节由 C++ 校验。

消费者：Phase 5 的 ``SchemaContract.semantic_validator`` 与 app-local unittest。本模块不
导入 ``runner``，也不定义共享 ABI 类型。

证据边界：只证明配置合同与登记完整性，不证明 PCL 算法、RVV 命中或性能。
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any, Mapping, Sequence

from jsonschema import Draft202012Validator
import yaml

from .contract_primitives import (
    FROZEN_CASES,
    APP_ROOT,
    fail,
    reject_non_finite,
    validate_pose,
)
from .frame_manifest import (
    load_frame_manifest,
    partition_frame_identities,
    resolve_input_file,
)

SCHEMA_ROOT = APP_ROOT / "config/schema"


def _load_yaml_mapping(path: Path) -> dict[str, Any]:
    try:
        value = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except UnicodeDecodeError as error:
        raise fail(f"YAML is not UTF-8: {path}") from error
    except (OSError, yaml.YAMLError) as error:
        raise fail(f"cannot load YAML {path}: {error}") from error
    if not isinstance(value, dict):
        raise fail(f"YAML top level must be an object: {path}")
    reject_non_finite(value)
    return value


def _schema_errors(value: Mapping[str, Any], schema_path: Path) -> list[str]:
    schema = _load_yaml_mapping(schema_path)
    try:
        Draft202012Validator.check_schema(schema)
    except Exception as error:
        raise fail(f"invalid app-local schema {schema_path}: {error}") from error
    errors = sorted(
        Draft202012Validator(schema).iter_errors(value),
        key=lambda item: tuple(str(part) for part in item.absolute_path),
    )
    rendered = []
    for error in errors:
        location = "$" + "".join(
            f"[{part}]" if isinstance(part, int) else f".{part}"
            for part in error.absolute_path
        )
        rendered.append(f"{location}: {error.message}")
    return rendered


def validate_config_mapping(value: Mapping[str, Any], config_type: str) -> dict[str, Any]:
    """按 app-local schema 和跨字段语义校验 dataset 或 experiment。"""

    if config_type not in {"dataset", "experiment"}:
        raise fail(f"unknown config type: {config_type!r}")
    if not isinstance(value, Mapping):
        raise fail(f"{config_type} config must be an object")
    copied = deepcopy(dict(value))
    reject_non_finite(copied)
    errors = _schema_errors(copied, SCHEMA_ROOT / f"{config_type}.schema.yaml")
    if errors:
        raise fail(f"{config_type} schema validation failed: {'; '.join(errors)}")

    if config_type == "dataset":
        generator = copied["generator"]
        if generator["frame_count"] != len(generator["pose_sequence"]):
            raise fail("generator.frame_count must equal pose_sequence length")
        if tuple(generator["case_labels"]) != FROZEN_CASES:
            raise fail("generator.case_labels must use the frozen case order")
        for index, pose in enumerate(generator["pose_sequence"]):
            validate_pose(pose, f"generator.pose_sequence[{index}]")
    else:
        algorithm = copied["algorithm"]
        if copied["mode"] == "pcl_icp":
            validate_pose(algorithm["initial_pose"], "algorithm.initial_pose")
        if copied["mode"] == "provided" and algorithm["min_correspondences"] != 16:
            raise fail("provided algorithm.min_correspondences must equal 16 in Phase 1")
        if copied["timing"]["exclusive_stages"] is not True:
            raise fail("timing.exclusive_stages must be true")
    return copied


def _config_leaf_paths(value: object, prefix: str) -> set[str]:
    if isinstance(value, Mapping):
        result: set[str] = set()
        for key, child in value.items():
            result.update(_config_leaf_paths(child, f"{prefix}.{key}"))
        return result
    return {prefix}


def validate_field_consumers_mapping(value: Mapping[str, Any]) -> dict[str, Any]:
    """验证字段登记表的唯一性和 producer/consumer/identity/stale 信息。"""

    if not isinstance(value, Mapping) or set(value) != {"schema_version", "fields"}:
        raise fail("field-consumers top level must contain schema_version and fields")
    if value["schema_version"] != 1 or not isinstance(value["fields"], list):
        raise fail("field-consumers schema_version/fields is invalid")
    required = {
        "path",
        "meaning_zh",
        "unit_or_range",
        "default_or_required",
        "producer",
        "consumer",
        "algorithm_impact",
        "identity_domains",
        "stale_scope",
    }
    paths: set[str] = set()
    for index, entry in enumerate(value["fields"]):
        if not isinstance(entry, Mapping) or set(entry) != required:
            raise fail(f"field-consumers fields[{index}] has an invalid field set")
        path = entry["path"]
        if not isinstance(path, str) or not path or path in paths:
            raise fail(f"field-consumers duplicate or invalid path: {path!r}")
        paths.add(path)
        for key in required - {"path", "consumer", "identity_domains"}:
            if not isinstance(entry[key], str) or not entry[key].strip():
                raise fail(f"field-consumers {path}.{key} must be non-empty")
        for key in ("consumer", "identity_domains"):
            child = entry[key]
            if not isinstance(child, list) or not child or not all(
                isinstance(item, str) and item.strip() for item in child
            ):
                raise fail(f"field-consumers {path}.{key} must be a non-empty string list")
    return deepcopy(dict(value))


def load_contract_bundle(
    dataset_path: Path,
    experiment_paths: Sequence[Path],
    field_consumers_path: Path,
    *,
    dataset_root: Path,
) -> dict[str, Any]:
    """加载配置、字段登记和 dataset 声明的实际 frame manifest。

    ``dataset_root`` 由调用方解析环境变量后传入。该入口在返回前闭合配置到输入文件的
    声明身份链，不复读 PCD/TSV 字节。正式 adapter 不调用此开发入口。
    """

    dataset = validate_config_mapping(_load_yaml_mapping(dataset_path), "dataset")
    experiments = [
        validate_config_mapping(_load_yaml_mapping(path), "experiment")
        for path in experiment_paths
    ]
    if {item["mode"] for item in experiments} != {"provided", "pcl_icp"}:
        raise fail("contract bundle must contain one provided and one pcl_icp experiment")
    expected_dataset_ref = f"datasets/{Path(dataset_path).name}"
    for experiment in experiments:
        if experiment["dataset_config"] != expected_dataset_ref:
            raise fail("experiment.dataset_config does not reference the selected dataset")

    registry = validate_field_consumers_mapping(_load_yaml_mapping(field_consumers_path))
    registered = {entry["path"] for entry in registry["fields"]}
    used = _config_leaf_paths(dataset, "dataset")
    for experiment in experiments:
        used.update(_config_leaf_paths(experiment, "experiment"))
    nonexistent = sorted(registered - used)
    if nonexistent:
        raise fail(f"field-consumers path does not exist in the config contract: {nonexistent}")
    missing = sorted(used - registered)
    if missing:
        raise fail(f"config leaf fields have no consumer registration: {missing}")
    manifest_path = resolve_input_file(dataset_root, dataset["frame_manifest"], "dataset.frame_manifest")
    manifest = load_frame_manifest(manifest_path, dataset, dataset_root)
    identities_by_mode = partition_frame_identities(manifest, dataset["generator"]["case_labels"])
    return {
        "dataset": dataset,
        "experiments": experiments,
        "field_consumers": registry,
        "manifest": manifest,
        "frame_identities_by_mode": identities_by_mode,
    }
