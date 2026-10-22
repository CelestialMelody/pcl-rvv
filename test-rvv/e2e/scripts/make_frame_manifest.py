"""扫描 synthetic 数据目录并生成稳定帧清单。

扫描器会逐帧读取 binary PCD 头和坐标有限性，核对对应 truth sidecar 的逐点
标签，再计算文件与清单 SHA-256。它拒绝未知帧、缺失配对、点数不符和非规范
文件，从而让 ``input_manifest_sha256`` 能由真实源文件闭环得到。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import struct
import tempfile
import uuid
from typing import Any


GENERATOR_VERSION = "synthetic-generator-v1"
DATASET_ID = "synthetic-v1"
_DATASET_IDS_BY_PROFILE = {
    "smoke": "synthetic-v1",
    "standard": "synthetic-standard",
    "stress": "synthetic-stress",
}
_FRAME_RE = re.compile(r"^frame-(\d{4})$")
_PCD_HEADER_BYTES = b"DATA binary\n"
_PROFILE_FRAME_COUNTS = {"smoke": 5, "standard": 30, "stress": 100}
_PROFILE_CONTRACTS = {
    "smoke": {"frames": 5, "min_points": 220, "max_points": 320, "obstacle_density_min": 0.15, "obstacle_density_max": 0.38},
    "standard": {"frames": 30, "min_points": 220, "max_points": 340, "obstacle_density_min": 0.15, "obstacle_density_max": 0.38},
    "stress": {"frames": 100, "min_points": 220, "max_points": 360, "obstacle_density_min": 0.15, "obstacle_density_max": 0.38},
}
_SCENE_FAMILIES = (
    "horizontal_ground", "sloped_ground", "mild_undulation", "box", "cylinder",
    "vehicle", "sparse_target", "outlier", "duplicate", "nonfinite",
)


class ManifestError(ValueError):
    """输入帧目录不满足一一对应或哈希清单合同。"""


def _canonical_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_manifest(path: Path, payload: dict[str, Any]) -> None:
    """先写同目录临时文件，再替换清单，避免读者看到截断 JSON。"""
    temporary = path.with_name(f".{path.name}.tmp-{uuid.uuid4().hex}")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(_canonical_bytes(payload).decode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _read_pcd(path: Path) -> tuple[list[tuple[float, float, float, float]], int]:
    raw = path.read_bytes()
    # PCD 头必须从字节 0 开始，并且恰好由十行固定顺序组成；不使用 find，
    # 以免前缀、重复键或头后垃圾被误当成合法 DATA 标记。
    lines: list[bytes] = []
    cursor = 0
    for _ in range(10):
        newline = raw.find(b"\n", cursor)
        if newline < 0:
            raise ManifestError(f"PCD header has too few lines: {path}")
        lines.append(raw[cursor:newline])
        cursor = newline + 1
    try:
        fixed = [
            (0, b"VERSION .7"),
            (1, b"FIELDS x y z intensity"),
            (2, b"SIZE 4 4 4 4"),
            (3, b"TYPE F F F F"),
            (4, b"COUNT 1 1 1 1"),
            (6, b"HEIGHT 1"),
            (7, b"VIEWPOINT 0 0 0 1 0 0 0"),
            (9, b"DATA binary"),
        ]
        for index, expected in fixed:
            if lines[index] != expected:
                raise ManifestError(f"PCD fixed header field violates the contract: {path}")
        width_match = re.fullmatch(rb"WIDTH ([1-9][0-9]*)", lines[5])
        points_match = re.fullmatch(rb"POINTS ([1-9][0-9]*)", lines[8])
        if width_match is None or points_match is None:
            raise ManifestError(f"PCD is missing a valid WIDTH/POINTS: {path}")
        width = int(width_match.group(1))
        point_count = int(points_match.group(1))
    except (UnicodeError, ValueError) as error:
        raise ManifestError(f"PCD header cannot be parsed: {path}") from error
    if point_count <= 0 or width != point_count:
        raise ManifestError(f"PCD WIDTH/POINTS mismatch: {path}")
    header_end = cursor
    payload = raw[header_end:]
    if len(payload) != point_count * 16:
        raise ManifestError(f"PCD binary length does not match the point count: {path}")
    points = [struct.unpack_from("<ffff", payload, offset) for offset in range(0, len(payload), 16)]
    return points, point_count


def _load_metadata(output_dir: Path) -> dict[str, Any]:
    path = output_dir / "dataset_metadata.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ManifestError(f"dataset_metadata.json is missing or cannot be parsed: {path}") from error
    if not isinstance(value, dict):
        raise ManifestError("dataset_metadata.json top level must be an object")
    required = {"schema_version", "dataset_id", "generator_version", "seed", "profile", "scene_families", "profile_contract"}
    if set(value) != required:
        raise ManifestError("dataset_metadata.json field set does not match the schema")
    if value["schema_version"] != 1:
        raise ManifestError("dataset_metadata.json schema_version is invalid")
    if value["generator_version"] != GENERATOR_VERSION:
        raise ManifestError("dataset_metadata.json generator_version is invalid")
    if not isinstance(value["seed"], int) or isinstance(value["seed"], bool) or value["seed"] < 0:
        raise ManifestError("dataset_metadata.json seed must be a non-negative integer")
    profile = value["profile"]
    if profile not in _PROFILE_CONTRACTS:
        raise ManifestError(f"dataset_metadata.json profile is invalid: {profile!r}")
    if value["dataset_id"] != _DATASET_IDS_BY_PROFILE[profile]:
        raise ManifestError("dataset_metadata.json dataset_id and profile are inconsistent")
    if value["scene_families"] != list(_SCENE_FAMILIES):
        raise ManifestError("dataset_metadata.json scene_families do not follow the fixed order")
    if value["profile_contract"] != _PROFILE_CONTRACTS[profile]:
        raise ManifestError("dataset_metadata.json profile_contract and profile are inconsistent")
    return value


def _read_truth(path: Path, frame_id: str, point_count: int, metadata: dict[str, Any]) -> tuple[list[dict[str, Any]], list[int]]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ManifestError(f"truth sidecar cannot be parsed: {path}") from error
    if not isinstance(value, dict) or value.get("frame_id") != frame_id:
        raise ManifestError(f"truth sidecar frame_id mismatch: {path}")
    required = {"schema_version", "frame_id", "generator_version", "seed", "profile", "parameter_summary", "point_count", "points", "ground_label", "instance_id", "finite"}
    if set(value) != required:
        raise ManifestError(f"truth sidecar field set does not match the schema: {path}")
    if value["schema_version"] != 1 or value["generator_version"] != GENERATOR_VERSION:
        raise ManifestError(f"truth sidecar version or generator_version is invalid: {path}")
    if value["seed"] != metadata["seed"] or value["profile"] != metadata["profile"]:
        raise ManifestError(f"truth sidecar seed/profile and metadata are inconsistent: {path}")
    if not isinstance(value["parameter_summary"], dict):
        raise ManifestError(f"truth sidecar parameter_summary must be an object: {path}")
    parameter_summary = value["parameter_summary"]
    if set(parameter_summary) != {"ground_models", "object_instances", "duplicate_source", "nonfinite_policy"}:
        raise ManifestError(f"truth sidecar parameter_summary fields are incomplete: {path}")
    if not isinstance(parameter_summary["ground_models"], list) or len(parameter_summary["ground_models"]) != 3 or not all(isinstance(item, str) for item in parameter_summary["ground_models"]):
        raise ManifestError(f"truth sidecar ground_models is invalid: {path}")
    if not isinstance(parameter_summary["object_instances"], dict) or set(parameter_summary["object_instances"]) != {"box", "cylinder", "vehicle", "sparse_target", "outlier"} or not all(isinstance(item, int) and not isinstance(item, bool) and item > 0 for item in parameter_summary["object_instances"].values()):
        raise ManifestError(f"truth sidecar object_instances is invalid: {path}")
    if not isinstance(parameter_summary["duplicate_source"], str) or not isinstance(parameter_summary["nonfinite_policy"], str):
        raise ManifestError(f"truth sidecar parameter summary type is invalid: {path}")
    if not isinstance(value["point_count"], int) or isinstance(value["point_count"], bool) or value["point_count"] != point_count:
        raise ManifestError(f"truth sidecar point_count is invalid: {path}")
    points = value.get("points")
    if not isinstance(points, list) or len(points) != point_count:
        raise ManifestError(f"truth sidecar point count does not match PCD: {path}")
    for key in ("ground_label", "instance_id", "finite"):
        values = value.get(key)
        if not isinstance(values, list) or len(values) != point_count:
            raise ManifestError(f"truth sidecar top-level {key} array does not match PCD: {path}")
        for array_index, array_value in enumerate(values):
            if key == "ground_label" and (not isinstance(array_value, int) or isinstance(array_value, bool) or array_value not in {-1, 0, 1}):
                raise ManifestError(f"truth top-level ground_label value is invalid: {path} index={array_index}")
            if key == "instance_id" and (not isinstance(array_value, int) or isinstance(array_value, bool) or array_value < 0):
                raise ManifestError(f"truth top-level instance_id type or value is invalid: {path} index={array_index}")
            if key == "finite" and not isinstance(array_value, bool):
                raise ManifestError(f"truth top-level finite must be a boolean: {path} index={array_index}")
    nonfinite: list[int] = []
    for index, item in enumerate(points):
        if not isinstance(item, dict) or not {"ground_label", "instance_id", "finite", "scene_family"} <= set(item):
            raise ManifestError(f"truth sidecar is missing per-point labels: {path} index={index}")
        if set(item) - {"ground_label", "instance_id", "finite", "scene_family", "nonfinite_reason"}:
            raise ManifestError(f"truth sidecar per-point fields contain unknown keys: {path} index={index}")
        label = item["ground_label"]
        instance = item["instance_id"]
        if not isinstance(label, int) or isinstance(label, bool) or label not in {-1, 0, 1}:
            raise ManifestError(f"truth ground_label value is invalid: {path} index={index}")
        if not isinstance(instance, int) or isinstance(instance, bool) or instance < 0:
            raise ManifestError(f"truth instance_id type or value is invalid: {path} index={index}")
        if item["scene_family"] not in _SCENE_FAMILIES:
            raise ManifestError(f"truth scene_family is invalid: {path} index={index}")
        if not isinstance(item["finite"], bool):
            raise ManifestError(f"truth finite field must be a boolean: {path} index={index}")
        if item["ground_label"] != value["ground_label"][index] or item["instance_id"] != value["instance_id"][index] or item["finite"] != value["finite"][index]:
            raise ManifestError(f"truth per-point object and top-level label arrays are inconsistent: {path} index={index}")
        if not item["finite"]:
            nonfinite.append(index)
            if item["ground_label"] != -1 or item["instance_id"] != 0:
                raise ManifestError(f"non-finite point must use ground_label=-1/instance_id=0: {path} index={index}")
            if item["scene_family"] != "nonfinite" or not isinstance(item.get("nonfinite_reason"), str):
                raise ManifestError(f"non-finite point must declare nonfinite_reason: {path} index={index}")
        elif label == 1 and instance != 0:
            raise ManifestError(f"ground point instance_id must be 0: {path} index={index}")
        elif label == 0 and instance == 0:
            raise ManifestError(f"obstacle point instance_id must be non-zero: {path} index={index}")
    return points, nonfinite


def _frame_record(output_dir: Path, frame_id: str, pcd_path: Path, truth_path: Path, metadata: dict[str, Any]) -> dict[str, Any]:
    points, point_count = _read_pcd(pcd_path)
    truth, declared_nonfinite = _read_truth(truth_path, frame_id, point_count, metadata)
    actual_nonfinite = [index for index, point in enumerate(points) if not all(math.isfinite(value) for value in point)]
    if actual_nonfinite != declared_nonfinite:
        raise ManifestError(f"PCD finiteness and truth injection locations are inconsistent: {frame_id}")
    finite_ground = sum(item["ground_label"] == 1 for item in truth if item["finite"])
    finite_obstacle = sum(item["ground_label"] == 0 for item in truth if item["finite"])
    pcd_sha = _sha256_file(pcd_path)
    truth_sha = _sha256_file(truth_path)
    source_sha = _sha256_bytes(_canonical_bytes({"pcd": pcd_sha, "truth": truth_sha}))
    families = sorted({str(item.get("scene_family", "unknown")) for item in truth})
    if set(families) != set(_SCENE_FAMILIES):
        raise ManifestError(f"frame {frame_id} does not cover all fixed scene families")
    profile_contract = _PROFILE_CONTRACTS[metadata["profile"]]
    if not profile_contract["min_points"] <= point_count <= profile_contract["max_points"]:
        raise ManifestError(f"frame {frame_id} point count is outside the profile contract")
    if not profile_contract["obstacle_density_min"] <= finite_obstacle / point_count <= profile_contract["obstacle_density_max"]:
        raise ManifestError(f"frame {frame_id} obstacle density is outside the profile contract")
    return {
        "frame_id": frame_id,
        "pcd": pcd_path.relative_to(output_dir).as_posix(),
        "truth": truth_path.relative_to(output_dir).as_posix(),
        "point_count": point_count,
        "ground_count": finite_ground,
        "obstacle_count": finite_obstacle,
        "obstacle_density": finite_obstacle / point_count,
        "scene_families": families,
        "nonfinite_indices": actual_nonfinite,
        "pcd_sha256": pcd_sha,
        "truth_sha256": truth_sha,
        "source_sha256": source_sha,
        "seed": metadata["seed"],
        "profile": metadata["profile"],
    }


def _build_manifest_payload(output_dir: Path, metadata: dict[str, Any], records: list[dict[str, Any]]) -> dict[str, Any]:
    source_sha = _sha256_bytes(_canonical_bytes({record["frame_id"]: record["source_sha256"] for record in records}))
    all_families = sorted({family for record in records for family in record["scene_families"]})
    payload = {
        "schema_version": 1,
        "manifest_type": "synthetic_frame_manifest",
        "dataset_id": metadata["dataset_id"],
        "generator_version": metadata.get("generator_version", GENERATOR_VERSION),
        "seed": metadata["seed"],
        "profile": metadata["profile"],
        "scene_families": all_families,
        "frame_count": len(records),
        "total_points": sum(record["point_count"] for record in records),
        "min_points": min(record["point_count"] for record in records),
        "max_points": max(record["point_count"] for record in records),
        "frames": records,
        "source_sha256": source_sha,
        "manifest_path": "frame_manifest.json",
    }
    payload["manifest_sha256"] = _sha256_bytes(_canonical_bytes(payload))
    payload["input_manifest_sha256"] = payload["manifest_sha256"]
    return payload


def make_frame_manifest(output_dir: Path) -> Any:
    """扫描并写出 ``frame_manifest.json``，返回 generator 的 DatasetManifest。"""
    output_dir = Path(output_dir)
    metadata = _load_metadata(output_dir)
    frames_dir = output_dir / "frames"
    truth_dir = output_dir / "truth"
    if not frames_dir.is_dir() or not truth_dir.is_dir():
        raise ManifestError("output directory must contain both frames/ and truth/ directories")
    pcd_files = sorted(frames_dir.glob("*.pcd"))
    truth_files = sorted(truth_dir.glob("*.truth.json"))
    pcd_ids: dict[str, Path] = {}
    truth_ids: dict[str, Path] = {}
    for path in pcd_files:
        match = _FRAME_RE.fullmatch(path.stem)
        if not match:
            raise ManifestError(f"found a non-canonical or extra PCD frame: {path.name}")
        pcd_ids[path.stem] = path
    for path in truth_files:
        frame_id = path.name.removesuffix(".truth.json")
        if not _FRAME_RE.fullmatch(frame_id):
            raise ManifestError(f"found a non-canonical or extra truth frame: {path.name}")
        truth_ids[frame_id] = path
    if not pcd_ids or set(pcd_ids) != set(truth_ids):
        missing_pcd = sorted(set(truth_ids) - set(pcd_ids))
        missing_truth = sorted(set(pcd_ids) - set(truth_ids))
        raise ManifestError(f"PCD/truth frame sets are inconsistent: missing_pcd={missing_pcd}, missing_truth={missing_truth}")
    profile = metadata.get("profile")
    expected_count = _PROFILE_FRAME_COUNTS.get(profile)
    expected_ids = {f"frame-{index:04d}" for index in range(expected_count)} if expected_count else set()
    if expected_ids and set(pcd_ids) != expected_ids:
        missing = sorted(expected_ids - set(pcd_ids))
        extra = sorted(set(pcd_ids) - expected_ids)
        raise ManifestError(f"frame numbering is non-contiguous or the count does not match: missing={missing}, extra={extra}")
    ordered_ids = sorted(pcd_ids)
    records = [_frame_record(output_dir, frame_id, pcd_ids[frame_id], truth_ids[frame_id], metadata) for frame_id in ordered_ids]
    payload = _build_manifest_payload(output_dir, metadata, records)
    manifest_path = output_dir / "frame_manifest.json"
    _atomic_write_manifest(manifest_path, payload)

    # 延迟导入避免脚本反向依赖；这里构造与生成器兼容的不可变记录。
    try:
        from scripts.generate_synthetic import DatasetManifest, FrameRecord
    except ModuleNotFoundError:  # 允许直接执行本脚本的 CLI。
        from generate_synthetic import DatasetManifest, FrameRecord

    frame_objects = tuple(FrameRecord(
        frame_id=record["frame_id"],
        pcd=record["pcd"],
        truth=record["truth"],
        point_count=record["point_count"],
        ground_count=record["ground_count"],
        obstacle_count=record["obstacle_count"],
        obstacle_density=record["obstacle_density"],
        scene_families=tuple(record["scene_families"]),
        nonfinite_indices=tuple(record["nonfinite_indices"]),
        pcd_sha256=record["pcd_sha256"],
        truth_sha256=record["truth_sha256"],
        source_sha256=record["source_sha256"],
    ) for record in records)
    return DatasetManifest(
        schema_version=payload["schema_version"],
        manifest_type=payload["manifest_type"],
        dataset_id=payload["dataset_id"],
        generator_version=payload["generator_version"],
        seed=payload["seed"],
        profile=payload["profile"],
        scene_families=tuple(payload["scene_families"]),
        frame_count=payload["frame_count"],
        total_points=payload["total_points"],
        min_points=payload["min_points"],
        max_points=payload["max_points"],
        frames=frame_objects,
        source_sha256=payload["source_sha256"],
        manifest_sha256=payload["manifest_sha256"],
    )


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="rebuild the synthetic-v1 frame manifest")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    manifest = make_frame_manifest(args.output)
    print(json.dumps(manifest.to_dict(), ensure_ascii=False, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
