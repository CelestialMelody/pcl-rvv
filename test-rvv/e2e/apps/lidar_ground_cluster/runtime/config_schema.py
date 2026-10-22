"""GroundCluster dataset/experiment 的 app-local schema 与语义校验。

本文件做什么：按 app-local JSON Schema（Draft 2020-12）加跨字段语义校验 dataset 与 experiment，
并复现原 ``runner/config.py`` 中 GroundCluster 专属的 synthetic profile / truth / SAC policy 检查。

本文件承接共享层 ``runner/config.py::_validate_semantics`` 与 ``resolve_experiment`` 中 GroundCluster
分支的行为；它是该应用配置校验的 app-local 真相源，不导入 ``runner``。

证据边界：只证明配置合同与语义约束；不证明 PCL 算法、RVV 命中或性能。
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any, Mapping

from jsonschema import Draft202012Validator
import yaml

from .contract_primitives import (
    CAPABILITIES,
    SAC_POLICY,
    SCHEMA_ROOT,
    fail,
    reject_non_finite,
)

# --------------------------------------------------------------------------------------
# 职责 1：schema 与语义校验
# --------------------------------------------------------------------------------------


def _load_yaml_mapping(path: Path) -> dict[str, Any]:
    try:
        value = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise fail(f"cannot load YAML {path}: {error}") from error
    if not isinstance(value, dict):
        raise fail(f"config top level must be an object: {path}")
    reject_non_finite(value)
    return value


def _schema_errors(value: Mapping[str, Any], schema_path: Path) -> list[str]:
    schema = _load_yaml_mapping(schema_path)
    Draft202012Validator.check_schema(schema)
    errors = sorted(
        Draft202012Validator(schema).iter_errors(value),
        key=lambda item: tuple(str(part) for part in item.absolute_path),
    )
    return [
        "$" + "".join(
            f"[{part}]" if isinstance(part, int) else f".{part}"
            for part in error.absolute_path
        ) + f": {error.message}"
        for error in errors
    ]


def validate_config_mapping(value: Mapping[str, Any], config_type: str) -> dict[str, Any]:
    """按 app-local schema 与 GroundCluster 跨字段语义校验 dataset 或 experiment。"""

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
        _validate_dataset_semantics(copied)
    else:
        _validate_experiment_semantics(copied)
    return copied


def _validate_dataset_semantics(config: Mapping[str, Any]) -> None:
    """复现 ``runner/config.py`` 对 GroundCluster dataset 的语义约束。"""

    truth = config["truth"]
    for axis in ("semantic", "instance"):
        if truth[axis] not in CAPABILITIES:
            raise fail(f"dataset truth.{axis} is invalid")
    adapter = config["adapter"]
    if adapter == "synthetic_pcd":
        if truth["semantic"] != truth["instance"]:
            raise fail("synthetic dataset truth must have equal semantic and instance capability")
        if truth["semantic"] not in {"required", "absent"}:
            raise fail("synthetic dataset truth must be required or absent")
    elif adapter == "semantickitti":
        if (truth["semantic"], truth["instance"]) != ("required", "partial"):
            raise fail("semantickitti dataset truth must be required/partial")


def _validate_experiment_semantics(config: Mapping[str, Any]) -> None:
    """复现 ``runner/config.py::_validate_semantics`` 与 SAC policy 约束。"""

    roi = config["algorithm"]["roi"]
    for axis in ("x", "y", "z"):
        if roi[f"min_{axis}"] >= roi[f"max_{axis}"]:
            raise fail(f"ROI {axis} axis must satisfy min < max")
    clustering = config["algorithm"]["clustering"]
    if clustering["min_size"] > clustering["max_size"]:
        raise fail("clustering must satisfy min_size <= max_size")
    sac_policy = config["algorithm"]["sac"]["seed_policy"]
    if sac_policy != SAC_POLICY:
        raise fail(f"unsupported SAC seed policy: {sac_policy}")


def validate_resolved_pair(
    experiment: Mapping[str, Any], dataset: Mapping[str, Any],
) -> None:
    """复现 ``resolve_experiment`` 中 GroundCluster 专属的一致性检查。"""

    if dataset.get("adapter") == "synthetic_pcd" and dataset.get("dataset_id") in {
        "synthetic-v1", "synthetic-standard", "synthetic-stress",
    }:
        generator = dataset.get("generator")
        expected = {
            "smoke": "synthetic-v1",
            "standard": "synthetic-standard",
            "stress": "synthetic-stress",
        }[experiment["profile"]]
        if dataset.get("dataset_id") != expected:
            raise fail(
                "synthetic dataset_id is inconsistent with experiment.profile: "
                f"experiment={experiment['profile']!r}, dataset_id={dataset.get('dataset_id')!r}"
            )
        if not isinstance(generator, Mapping) or generator.get("profile") != experiment["profile"]:
            declared = generator.get("profile") if isinstance(generator, Mapping) else None
            raise fail(
                "synthetic experiment profile is inconsistent with dataset generator.profile: "
                f"experiment={experiment['profile']!r}, dataset={declared!r}"
            )
    experiment_truth = dict(experiment["truth"])
    dataset_truth = dict(dataset["truth"])
    if experiment_truth != dataset_truth:
        raise fail(
            "experiment truth is inconsistent with dataset truth; the experiment cannot rewrite "
            "dataset capability"
        )

