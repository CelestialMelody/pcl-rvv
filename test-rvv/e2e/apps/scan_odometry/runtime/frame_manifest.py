"""frame-pair manifest（帧对清单）、路径与声明摘要组合身份。

本文件做什么：校验帧顺序、模式专属字段、输入路径与声明摘要的规范帧对身份；派生
``source_sha256`` 兼容身份与 ``input_manifest_sha256`` 数据集输入身份，再把清单按正式
mode 分区成两个独立执行集合。

消费者：``runtime.config_schema.load_contract_bundle`` 和应用本地单元测试；正式 adapter
只复用路径与身份辅助函数，不调用该 bundle 入口。本模块不导入 ``config_schema``。

证据边界：只证明路径、声明摘要和清单结构；真实 PCD/TSV 字节 SHA 由 C++ 入口检查。
本模块不证明 PCL 算法、QEMU 或性能。
"""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path, PurePosixPath
import re
from typing import Any, Mapping, Sequence

from .contract_primitives import (
    FROZEN_CASES,
    canonical_json_bytes,
    fail,
    sha256_bytes,
    validate_pose,
)

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


def derive_source_sha256(entry: Mapping[str, Any]) -> str:
    """按冻结公式派生兼容当前 runner 的 frame-pair 输入身份。"""

    keys = (
        "dataset_id",
        "frame_pair_id",
        "mode",
        "source_cloud_sha256",
        "source_frame_id",
        "target_cloud_sha256",
        "target_frame_id",
    )
    try:
        payload = {key: entry[key] for key in keys}
    except KeyError as error:
        raise fail(f"source_sha256 input misses {error.args[0]}") from error
    payload["schema_version"] = 1
    if entry.get("mode") == "provided":
        try:
            payload["correspondence_sha256"] = entry["correspondence_sha256"]
        except KeyError as error:
            raise fail("provided source_sha256 input misses correspondence_sha256") from error
    elif entry.get("mode") != "pcl_icp":
        raise fail(f"source_sha256 input has unknown mode: {entry.get('mode')!r}")
    return sha256_bytes(canonical_json_bytes(payload))


def derive_input_manifest_sha256(frames: Sequence[Mapping[str, Any]]) -> str:
    ordered = sorted((dict(frame) for frame in frames), key=lambda item: item["sequence_index"])
    return sha256_bytes(canonical_json_bytes(ordered))


def _require_relative_path(value: object, field_name: str) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value:
        raise fail(f"{field_name} must be a non-empty POSIX relative path")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise fail(f"{field_name} path escapes the dataset root: {value!r}")
    return path


def resolve_input_file(root: Path, value: object, field_name: str) -> Path:
    """把清单里的相对路径解析为 dataset root 内的普通非 symlink 文件。"""

    relative = _require_relative_path(value, field_name)
    root = Path(root).resolve()
    candidate = root.joinpath(*relative.parts)
    try:
        if candidate.is_symlink():
            raise fail(f"{field_name} must not be a symlink: {value}")
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError as error:
        raise fail(f"{field_name} does not exist: {value}") from error
    if root not in resolved.parents or not resolved.is_file():
        raise fail(f"{field_name} is not a regular file inside the dataset root: {value}")
    return resolved


def _expect_sha(value: object, field_name: str) -> str:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise fail(f"{field_name} must be a lowercase SHA-256")
    return value


def validate_frame_manifest_mapping(
    manifest: Mapping[str, Any],
    dataset: Mapping[str, Any],
    dataset_root: Path,
) -> dict[str, Any]:
    """校验帧顺序、模式字段、路径、声明摘要和规范组合身份，不复读输入字节。"""

    if not isinstance(manifest, Mapping):
        raise fail("frame manifest top level must be an object")
    expected_top = {"schema_version", "dataset_id", "frame_count", "input_manifest_sha256", "frames"}
    if set(manifest) != expected_top:
        raise fail(f"frame manifest has unknown or missing fields: {sorted(set(manifest) ^ expected_top)}")
    frames = manifest["frames"]
    if manifest["schema_version"] != 1 or not isinstance(frames, list):
        raise fail("frame manifest schema_version/frames is invalid")
    if manifest["dataset_id"] != dataset["dataset_id"]:
        raise fail("frame manifest dataset_id does not match dataset config")
    if manifest["frame_count"] != len(frames) or len(frames) != dataset["generator"]["frame_count"]:
        raise fail("frame manifest frame_count does not match entries or dataset generator")

    common = {
        "frame_id", "sequence_index", "frame_pair_id", "mode", "source_frame_id",
        "target_frame_id", "source_pcd", "source_cloud_sha256", "target_pcd",
        "target_cloud_sha256", "source_sha256", "truth_pose", "case_tags",
    }
    seen_frame_ids: set[str] = set()
    seen_pair_ids: set[str] = set()
    copied_frames: list[dict[str, Any]] = []
    for index, raw in enumerate(frames):
        if not isinstance(raw, Mapping):
            raise fail(f"frames[{index}] must be an object")
        entry = dict(raw)
        mode = entry.get("mode")
        expected = common | ({"correspondence_tsv", "correspondence_sha256"} if mode == "provided" else set())
        if mode not in {"provided", "pcl_icp"} or set(entry) != expected:
            raise fail(f"frames[{index}] mode {mode!r} has unknown, missing, or forbidden fields")
        if entry["sequence_index"] != index:
            raise fail(f"frames[{index}].sequence_index must be contiguous from zero")
        expected_frame_id = f"pair-{index:06d}"
        if entry["frame_id"] != expected_frame_id or entry["frame_id"] in seen_frame_ids:
            raise fail(f"frames[{index}].frame_id is invalid or duplicate")
        seen_frame_ids.add(entry["frame_id"])
        for name in ("source_frame_id", "target_frame_id"):
            if not isinstance(entry[name], str) or _ID_RE.fullmatch(entry[name]) is None:
                raise fail(f"frames[{index}].{name} is invalid")
        expected_pair_id = (
            f"{dataset['dataset_id']}:{index}:"
            f"{entry['source_frame_id']}->{entry['target_frame_id']}"
        )
        if entry["frame_pair_id"] != expected_pair_id or entry["frame_pair_id"] in seen_pair_ids:
            raise fail(f"frames[{index}].frame_pair_id is invalid or duplicate")
        seen_pair_ids.add(entry["frame_pair_id"])

        resolve_input_file(dataset_root, entry["source_pcd"], f"frames[{index}].source_pcd")
        resolve_input_file(dataset_root, entry["target_pcd"], f"frames[{index}].target_pcd")
        for name in ("source_cloud_sha256", "target_cloud_sha256"):
            _expect_sha(entry[name], f"frames[{index}].{name}")
        if mode == "provided":
            resolve_input_file(
                dataset_root,
                entry["correspondence_tsv"],
                f"frames[{index}].correspondence_tsv",
            )
            _expect_sha(entry["correspondence_sha256"], f"frames[{index}].correspondence_sha256")
        declared_source = _expect_sha(entry["source_sha256"], f"frames[{index}].source_sha256")
        if derive_source_sha256({**entry, "dataset_id": dataset["dataset_id"]}) != declared_source:
            raise fail(f"frames[{index}].source_sha256 does not match canonical pair identity")
        validate_pose(entry["truth_pose"], f"frames[{index}].truth_pose", allow_null=not dataset["truth_available"])
        tags = entry["case_tags"]
        if not isinstance(tags, list) or len(tags) != 1 or tags[0] not in FROZEN_CASES:
            raise fail(f"frames[{index}].case_tags must contain one frozen case label")
        copied_frames.append(entry)

    derived_manifest_sha = derive_input_manifest_sha256(copied_frames)
    declared_manifest_sha = _expect_sha(manifest["input_manifest_sha256"], "input_manifest_sha256")
    if derived_manifest_sha != declared_manifest_sha:
        raise fail("frame manifest input_manifest_sha256 does not match frames")
    if dataset["input_manifest_sha256"] != declared_manifest_sha:
        raise fail("dataset input_manifest_sha256 does not match frame manifest")
    return deepcopy(dict(manifest))


def load_frame_manifest(path: Path, dataset: Mapping[str, Any], dataset_root: Path) -> dict[str, Any]:
    """读取严格 manifest JSON（拒绝 NaN/Infinity 常量）并做完整校验。"""

    try:
        raw = json.loads(
            Path(path).read_text(encoding="utf-8"),
            parse_constant=lambda token: (_ for _ in ()).throw(ValueError(token)),
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        raise fail(f"cannot load strict frame manifest JSON {path}: {error}") from error
    return validate_frame_manifest_mapping(raw, dataset, dataset_root)


def partition_frame_identities(
    manifest: Mapping[str, Any],
    expected_case_labels: Sequence[str],
) -> dict[str, tuple[dict[str, Any], ...]]:
    """按正式 mode 分组 frame identity，并要求每组完整覆盖冻结 case 集合。

    Dataset ``frame_count`` 是两个 mode 的总 frame-pair 数。此函数把总清单变成两个
    独立执行集合，防止下游把 12 条记录解释为单一 mode 的连续输入。
    """

    grouped: dict[str, list[dict[str, Any]]] = {"provided": [], "pcl_icp": []}
    for frame in manifest["frames"]:
        mode = frame["mode"]
        if mode not in grouped:
            raise fail(f"frame manifest contains unsupported mode: {mode!r}")
        grouped[mode].append({
            "dataset_id": manifest["dataset_id"],
            "frame_id": frame["frame_id"],
            "frame_pair_id": frame["frame_pair_id"],
            "sequence_index": frame["sequence_index"],
            "source_sha256": frame["source_sha256"],
            "case": frame["case_tags"][0],
            "mode": mode,
        })

    expected_cases = set(expected_case_labels)
    if not expected_cases:
        raise fail("dataset generator case_labels must not be empty")
    for mode, identities in grouped.items():
        actual_cases = [identity["case"] for identity in identities]
        if len(identities) != len(expected_cases) or set(actual_cases) != expected_cases:
            raise fail(
                f"mode {mode} must contain exactly one frame identity for every frozen case"
            )
        if len(set(actual_cases)) != len(actual_cases):
            raise fail(f"mode {mode} contains duplicate case identities")
    provided_pairs = {item["frame_pair_id"] for item in grouped["provided"]}
    icp_pairs = {item["frame_pair_id"] for item in grouped["pcl_icp"]}
    provided_sources = {item["source_sha256"] for item in grouped["provided"]}
    icp_sources = {item["source_sha256"] for item in grouped["pcl_icp"]}
    if not provided_pairs.isdisjoint(icp_pairs) or not provided_sources.isdisjoint(icp_sources):
        raise fail("provided and pcl_icp frame identity sets must be independent")
    return {mode: tuple(identities) for mode, identities in grouped.items()}
