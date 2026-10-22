"""确定性 fixture 生成。

本文件做什么：用固定 seed 生成六类冻结 case（correct / outlier / dropout /
planar-non-collinear / collinear / coincident）的 ASCII PCD、provided TSV 和两种正式
mode 的 frame-pair manifest（帧对清单），并保证逐字节可重建。生成器拒绝覆盖已存在目录，
因此不会改写当前正式 fixture。

消费者：app-local unittest 的字节确定性回归，以及需要重建等价 fixture 时的显式入口。

证据边界：只证明输入生成的确定性，不产生 PCL 算法、RVV 或性能结论。
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import random
from typing import Any, Sequence

from .contract_primitives import FROZEN_CASES, fail, sha256_file
from .frame_manifest import derive_input_manifest_sha256, derive_source_sha256

DATASET_ID = "scan-odometry-synthetic-standard"


def _write_ascii_pcd(path: Path, points: Sequence[tuple[float, float, float]]) -> None:
    header = (
        "# .PCD v0.7 - Point Cloud Data file format\nVERSION 0.7\nFIELDS x y z\n"
        "SIZE 4 4 4\nTYPE F F F\nCOUNT 1 1 1\n"
        f"WIDTH {len(points)}\nHEIGHT 1\nVIEWPOINT 0 0 0 1 0 0 0\n"
        f"POINTS {len(points)}\nDATA ascii\n"
    )
    body = "".join(f"{x:.9g} {y:.9g} {z:.9g}\n" for x, y, z in points)
    path.write_text(header + body, encoding="utf-8")


def _rigid_pose(angle: float, translation: tuple[float, float, float]) -> list[float]:
    cosine, sine = math.cos(angle), math.sin(angle)
    tx, ty, tz = translation
    return [
        cosine, -sine, 0.0, tx,
        sine, cosine, 0.0, ty,
        0.0, 0.0, 1.0, tz,
        0.0, 0.0, 0.0, 1.0,
    ]


def _transform(
    points: Sequence[tuple[float, float, float]], pose: Sequence[float]
) -> list[tuple[float, float, float]]:
    transformed = []
    for x, y, z in points:
        transformed.append((
            pose[0] * x + pose[1] * y + pose[2] * z + pose[3],
            pose[4] * x + pose[5] * y + pose[6] * z + pose[7],
            pose[8] * x + pose[9] * y + pose[10] * z + pose[11],
        ))
    return transformed


def _case_points(case: str, rng: random.Random) -> list[tuple[float, float, float]]:
    if case == "planar-non-collinear":
        return [(float(i % 5) - 2.0, float(i // 5) - 1.5, 0.0) for i in range(20)]
    if case == "collinear":
        return [(float(i) * 0.25, float(i) * 0.5, float(i) * -0.125) for i in range(20)]
    if case == "coincident":
        return [(1.0, -2.0, 0.5) for _ in range(20)]
    return [
        (rng.uniform(-8.0, 8.0), rng.uniform(-8.0, 8.0), rng.uniform(-2.0, 2.0))
        for _ in range(20)
    ]


def generate_synthetic_dataset(output_root: Path, *, seed: int) -> dict[str, Any]:
    """生成六类确定性样本的两种 mode 清单；已有目标一律拒绝覆盖。"""

    output_root = Path(output_root)
    if output_root.exists():
        raise fail(f"generator refuses to overwrite existing output: {output_root}")
    clouds = output_root / "clouds"
    correspondences = output_root / "correspondences"
    clouds.mkdir(parents=True)
    correspondences.mkdir()
    rng = random.Random(seed)
    material: list[tuple[str, str, str, list[float]]] = []
    for case_index, case in enumerate(FROZEN_CASES):
        source = _case_points(case, rng)
        pose = _rigid_pose(0.03 * (case_index + 1), (0.1 * (case_index + 1), -0.04, 0.02))
        target = _transform(source, pose)
        if case == "outlier":
            x, y, z = target[-1]
            target[-1] = (x + 25.0, y - 10.0, z + 7.0)
        source_rel = f"clouds/{case}-source.pcd"
        target_rel = f"clouds/{case}-target.pcd"
        _write_ascii_pcd(output_root / source_rel, source)
        _write_ascii_pcd(output_root / target_rel, target)
        tsv_rel = f"correspondences/{case}.tsv"
        selected = [index for index in range(20) if not (case == "dropout" and index % 5 == 0)]
        rows = []
        for index in selected:
            dx = source[index][0] - target[index][0]
            dy = source[index][1] - target[index][1]
            dz = source[index][2] - target[index][2]
            rows.append(f"{index}\t{index}\t{dx * dx + dy * dy + dz * dz:.17g}\n")
        (output_root / tsv_rel).write_text("".join(rows), encoding="utf-8")
        material.append((case, source_rel, target_rel, pose))

    frames: list[dict[str, Any]] = []
    for mode in ("provided", "pcl_icp"):
        for case, source_rel, target_rel, pose in material:
            sequence = len(frames)
            source_frame_id = f"{case}-source"
            target_frame_id = f"{case}-target"
            entry: dict[str, Any] = {
                "frame_id": f"pair-{sequence:06d}",
                "sequence_index": sequence,
                "frame_pair_id": f"{DATASET_ID}:{sequence}:{source_frame_id}->{target_frame_id}",
                "mode": mode,
                "source_frame_id": source_frame_id,
                "target_frame_id": target_frame_id,
                "source_pcd": source_rel,
                "source_cloud_sha256": sha256_file(output_root / source_rel),
                "target_pcd": target_rel,
                "target_cloud_sha256": sha256_file(output_root / target_rel),
                "truth_pose": pose,
                "case_tags": [case],
            }
            if mode == "provided":
                entry["correspondence_tsv"] = f"correspondences/{case}.tsv"
                entry["correspondence_sha256"] = sha256_file(output_root / entry["correspondence_tsv"])
            entry["source_sha256"] = derive_source_sha256({**entry, "dataset_id": DATASET_ID})
            frames.append(entry)
    manifest = {
        "schema_version": 1,
        "dataset_id": DATASET_ID,
        "frame_count": len(frames),
        "input_manifest_sha256": derive_input_manifest_sha256(frames),
        "frames": frames,
    }
    (output_root / "frame-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    return manifest
