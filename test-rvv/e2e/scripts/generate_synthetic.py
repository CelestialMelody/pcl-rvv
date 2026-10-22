"""生成可重建的 LiDAR 自建样本。

本脚本只使用 Python 标准库。每帧由固定场景族组成，写成小端 binary PCD，
并以同一源点顺序写出 JSON 真值。输出目录只包含数据、真值和规范化帧清单，
不会创建 PCL、构建目录或运行日志。
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import math
import ctypes
import errno
import os
from pathlib import Path
import random
import shutil
import struct
import tempfile
import uuid
from typing import Any


GENERATOR_VERSION = "synthetic-generator-v1"
DATASET_ID = "synthetic-v1"


def dataset_id_for_profile(profile: str) -> str:
    """返回 profile 对应的数据身份，防止不同规模共用输入指纹。"""
    return DATASET_ID if profile == "smoke" else f"synthetic-{profile}"
SCENE_FAMILIES = (
    "horizontal_ground",
    "sloped_ground",
    "mild_undulation",
    "box",
    "cylinder",
    "vehicle",
    "sparse_target",
    "outlier",
    "duplicate",
    "nonfinite",
)

# 这些范围同时写入配置文档和 manifest，测试只依赖这里的公开合同。
PROFILES: dict[str, dict[str, Any]] = {
    "smoke": {
        "frames": 5,
        "min_points": 220,
        "max_points": 320,
        "obstacle_density_min": 0.15,
        "obstacle_density_max": 0.38,
    },
    "standard": {
        "frames": 30,
        "min_points": 220,
        "max_points": 340,
        "obstacle_density_min": 0.15,
        "obstacle_density_max": 0.38,
    },
    "stress": {
        "frames": 100,
        "min_points": 220,
        "max_points": 360,
        "obstacle_density_min": 0.15,
        "obstacle_density_max": 0.38,
    },
}

_PCD_HEADER = (
    "VERSION .7\n"
    "FIELDS x y z intensity\n"
    "SIZE 4 4 4 4\n"
    "TYPE F F F F\n"
    "COUNT 1 1 1 1\n"
    "WIDTH {point_count}\n"
    "HEIGHT 1\n"
    "VIEWPOINT 0 0 0 1 0 0 0\n"
    "POINTS {point_count}\n"
    "DATA binary\n"
).encode("ascii")


@dataclass(frozen=True)
class FrameRecord:
    """一帧源文件及其真值的相对路径、摘要和场景统计。"""

    frame_id: str
    pcd: str
    truth: str
    point_count: int
    ground_count: int
    obstacle_count: int
    obstacle_density: float
    scene_families: tuple[str, ...]
    nonfinite_indices: tuple[int, ...]
    pcd_sha256: str
    truth_sha256: str
    source_sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "frame_id": self.frame_id,
            "pcd": self.pcd,
            "truth": self.truth,
            "point_count": self.point_count,
            "ground_count": self.ground_count,
            "obstacle_count": self.obstacle_count,
            "obstacle_density": self.obstacle_density,
            "scene_families": list(self.scene_families),
            "nonfinite_indices": list(self.nonfinite_indices),
            "pcd_sha256": self.pcd_sha256,
            "truth_sha256": self.truth_sha256,
            "source_sha256": self.source_sha256,
        }


@dataclass(frozen=True)
class DatasetManifest:
    """帧清单的稳定摘要；路径字段始终相对输出根目录。"""

    schema_version: int
    manifest_type: str
    dataset_id: str
    generator_version: str
    seed: int
    profile: str
    scene_families: tuple[str, ...]
    frame_count: int
    total_points: int
    min_points: int
    max_points: int
    frames: tuple[FrameRecord, ...]
    source_sha256: str
    manifest_sha256: str
    manifest_path: str = "frame_manifest.json"

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "manifest_type": self.manifest_type,
            "dataset_id": self.dataset_id,
            "generator_version": self.generator_version,
            "seed": self.seed,
            "profile": self.profile,
            "scene_families": list(self.scene_families),
            "frame_count": self.frame_count,
            "total_points": self.total_points,
            "min_points": self.min_points,
            "max_points": self.max_points,
            "frames": [frame.to_dict() for frame in self.frames],
            "source_sha256": self.source_sha256,
            "manifest_sha256": self.manifest_sha256,
            "input_manifest_sha256": self.manifest_sha256,
            "manifest_path": self.manifest_path,
        }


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


def _rename_noreplace(source: Path, target: Path) -> None:
    """使用 renameat2(RENAME_NOREPLACE) 发布完整目录，绝不覆盖旧输出。"""
    libc = ctypes.CDLL(None, use_errno=True)
    renameat2 = getattr(libc, "renameat2", None)
    if renameat2 is None:
        raise OSError(errno.ENOTSUP, "platform does not support atomic no-replace")
    renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    renameat2.restype = ctypes.c_int
    result = renameat2(-100, os.fsencode(source.resolve()), -100, os.fsencode(target.resolve()), 1)
    if result != 0:
        number = ctypes.get_errno()
        if number == errno.EEXIST:
            raise FileExistsError(f"output directory already exists; refusing to overwrite: {target}")
        raise OSError(number, os.strerror(number))


def _add_point(points: list[tuple[float, float, float, float]], truth: list[dict[str, Any]], x: float, y: float, z: float, intensity: float, ground: int, instance: int, family: str) -> None:
    points.append((float(x), float(y), float(z), float(intensity)))
    truth.append({"ground_label": int(ground), "instance_id": int(instance), "finite": True, "scene_family": family})


def _ground_height(family: str, x: float, y: float) -> float:
    if family == "horizontal_ground":
        return 0.0
    if family == "sloped_ground":
        return 0.035 * x + 0.012 * y
    return 0.06 * math.sin(x * 0.42) * math.cos(y * 0.31)


def _make_frame(seed: int, frame_index: int, profile: str) -> tuple[list[tuple[float, float, float, float]], list[dict[str, Any]], dict[str, Any]]:
    rng = random.Random((seed << 16) ^ (frame_index * 0x9E3779B1))
    profile_spec = PROFILES[profile]
    # 帧规模随索引和种子确定性变化，始终落在 profile 合同范围内。
    span = profile_spec["max_points"] - profile_spec["min_points"] + 1
    target_count = profile_spec["min_points"] + ((seed + frame_index * 37) % span)
    points: list[tuple[float, float, float, float]] = []
    truth: list[dict[str, Any]] = []

    # 三种地面各占相同份额，确保每帧都能检验平面、坡地和轻微起伏。
    ground_count = max(150, target_count * 2 // 3)
    for index in range(ground_count):
        family = SCENE_FAMILIES[index % 3]
        x = -14.0 + 28.0 * ((index * 17 + frame_index * 3) % ground_count) / ground_count
        y = -10.0 + 20.0 * ((index * 29 + seed) % ground_count) / ground_count
        z = _ground_height(family, x, y)
        _add_point(points, truth, x, y, z, 0.1 + 0.01 * (index % 5), 1, 0, family)

    # 障碍物使用稳定实例编号，便于后续聚类输出和真值匹配。
    obstacle_budget = target_count - ground_count - 3
    object_specs = (
        ("box", 1, 34),
        ("cylinder", 2, 30),
        ("vehicle", 3, 38),
        ("sparse_target", 4, 6),
        ("outlier", 5, 5),
    )
    object_points = max(len(object_specs), obstacle_budget)
    # 先给每个场景族一个点，再按名义规模循环分配剩余预算，保证低规模 smoke
    # 也不会悄悄丢失 sparse/outlier 等边界场景。
    counts = [1 for _ in object_specs]
    remaining = object_points - len(object_specs)
    while remaining:
        progressed = False
        for object_index, (_, _, nominal) in enumerate(object_specs):
            if counts[object_index] < nominal and remaining:
                counts[object_index] += 1
                remaining -= 1
                progressed = True
        if not progressed:
            break
    cursor = 0
    for object_index, (family, instance, nominal) in enumerate(object_specs):
        count = counts[object_index]
        for local in range(count):
            if family == "box":
                x = -4.0 + (local % 7) * 0.28 + frame_index * 0.01
                y = -1.5 + (local // 7) * 0.24
                z = 0.2 + (local % 4) * 0.35
            elif family == "cylinder":
                angle = 2.0 * math.pi * local / max(1, count)
                radius = 0.65 + 0.04 * (local % 3)
                x = 2.2 + radius * math.cos(angle)
                y = -2.0 + radius * math.sin(angle)
                z = 0.3 + (local % 6) * 0.25
            elif family == "vehicle":
                x = 5.0 + (local % 8) * 0.34
                y = 2.2 + (local // 8) * 0.3
                z = 0.35 + (local % 3) * 0.32
            elif family == "sparse_target":
                x = -7.0 + local * 0.3
                y = 5.0 - local * 0.2
                z = 0.8 + local * 0.1
            else:  # 离群点留在 ROI 外，用于验证输入清理但仍保留源真值。
                x = 25.0 + local * 2.0
                y = -24.0 - local
                z = 3.0 + local
            _add_point(points, truth, x, y, z, 0.6 + rng.random() * 0.2, 0, instance, family)
        cursor += count
        if cursor >= object_points:
            break

    # 重复点是合法有限输入，复制第一个箱体点但使用独立真值记录。
    duplicate_source = next((point for point, item in zip(points, truth) if item["scene_family"] == "box"), points[ground_count])
    points.append(duplicate_source)
    truth.append({"ground_label": 0, "instance_id": 1, "finite": True, "scene_family": "duplicate"})

    # 只有这里注入 NaN/Inf；非有限点的标签固定为 ignore（-1）和 instance=0。
    nonfinite_indices = (len(points), len(points) + 1)
    points.append((math.nan, 0.0, 0.0, 0.0))
    truth.append({"ground_label": -1, "instance_id": 0, "finite": False, "scene_family": "nonfinite", "nonfinite_reason": "nan_x"})
    points.append((0.0, 0.0, math.inf, 0.0))
    truth.append({"ground_label": -1, "instance_id": 0, "finite": False, "scene_family": "nonfinite", "nonfinite_reason": "pos_inf_z"})

    # 若预算尚未耗尽，重复追加确定性地面点，保持 profile 的点数范围。
    fill_index = 0
    while len(points) < target_count:
        x = -12.0 + (fill_index % 24) * 0.5
        y = -8.0 + ((fill_index // 24) % 16) * 0.5
        _add_point(points, truth, x, y, _ground_height("horizontal_ground", x, y), 0.2, 1, 0, "horizontal_ground")
        fill_index += 1

    finite_obstacles = sum(item["ground_label"] == 0 for item in truth)
    summary = {
        "ground_count": sum(item["ground_label"] == 1 for item in truth),
        "obstacle_count": finite_obstacles,
        "obstacle_density": finite_obstacles / len(points),
        "nonfinite_indices": nonfinite_indices,
        "scene_parameters": {
            "ground_models": ["z=0", "z=0.035*x+0.012*y", "z=0.06*sin(0.42*x)*cos(0.31*y)"],
            "object_instances": {"box": 1, "cylinder": 2, "vehicle": 3, "sparse_target": 4, "outlier": 5},
            "duplicate_source": "first_box_point",
            "nonfinite_policy": "ground_label=-1, instance_id=0, finite=false",
        },
    }
    return points, truth, summary


def _write_frame(output_dir: Path, frame_id: str, points: list[tuple[float, float, float, float]], truth: list[dict[str, Any]], summary: dict[str, Any], seed: int, profile: str) -> None:
    frames_dir = output_dir / "frames"
    truth_dir = output_dir / "truth"
    frames_dir.mkdir(parents=True, exist_ok=True)
    truth_dir.mkdir(parents=True, exist_ok=True)
    pcd_path = frames_dir / f"{frame_id}.pcd"
    truth_path = truth_dir / f"{frame_id}.truth.json"
    header = _PCD_HEADER.decode("ascii").format(point_count=len(points)).encode("ascii")
    payload = b"".join(struct.pack("<ffff", *point) for point in points)
    pcd_path.write_bytes(header + payload)
    truth_payload = {
        "schema_version": 1,
        "frame_id": frame_id,
        "generator_version": GENERATOR_VERSION,
        "seed": seed,
        "profile": profile,
        "parameter_summary": summary["scene_parameters"],
        "point_count": len(truth),
        "points": truth,
        "ground_label": [item["ground_label"] for item in truth],
        "instance_id": [item["instance_id"] for item in truth],
        "finite": [item["finite"] for item in truth],
    }
    truth_path.write_bytes(_canonical_bytes(truth_payload))


def _manifest_from_existing(output_dir: Path) -> DatasetManifest:
    """延迟导入清单扫描器，避免生成器依赖自身解析实现。"""
    try:
        from scripts.make_frame_manifest import make_frame_manifest
    except ModuleNotFoundError:  # 允许 ``python scripts/generate_synthetic.py`` 直接运行。
        from make_frame_manifest import make_frame_manifest

    return make_frame_manifest(output_dir)


def generate_dataset(seed: int, profile: str, output_dir: Path) -> DatasetManifest:
    """生成指定 seed/profile 的数据并返回规范化帧清单。"""
    if not isinstance(seed, int) or isinstance(seed, bool) or seed < 0:
        raise ValueError("seed must be a non-negative integer")
    if profile not in PROFILES:
        raise ValueError(f"unknown profile: {profile!r}; valid values are {sorted(PROFILES)}")
    output_dir = Path(output_dir)
    if output_dir.exists():
        raise FileExistsError(f"output directory already exists; refusing to overwrite existing data: {output_dir}")
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{output_dir.name}.tmp-", dir=output_dir.parent))
    published = False
    try:
        manifest = _generate_into(seed, profile, staging)
        _rename_noreplace(staging, output_dir)
        published = True
    finally:
        if not published:
            shutil.rmtree(staging, ignore_errors=True)
    return manifest


def _generate_into(seed: int, profile: str, output_dir: Path) -> DatasetManifest:
    """在 staging 目录中完成全部文件写入和清单扫描。"""
    metadata = {
        "schema_version": 1,
        "dataset_id": dataset_id_for_profile(profile),
        "generator_version": GENERATOR_VERSION,
        "seed": seed,
        "profile": profile,
        "scene_families": list(SCENE_FAMILIES),
        "profile_contract": PROFILES[profile],
    }
    (output_dir / "dataset_metadata.json").write_bytes(_canonical_bytes(metadata))
    for frame_index in range(PROFILES[profile]["frames"]):
        frame_id = f"frame-{frame_index:04d}"
        points, truth, summary = _make_frame(seed, frame_index, profile)
        _write_frame(output_dir, frame_id, points, truth, summary, seed, profile)
    return _manifest_from_existing(output_dir)


def main() -> int:
    parser = argparse.ArgumentParser(description="generate deterministic LiDAR synthetic-v1 data")
    parser.add_argument("--seed", type=int, required=True, help="non-negative random seed")
    parser.add_argument("--profile", choices=sorted(PROFILES), required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    manifest = generate_dataset(args.seed, args.profile, args.output)
    print(json.dumps(manifest.to_dict(), ensure_ascii=False, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
