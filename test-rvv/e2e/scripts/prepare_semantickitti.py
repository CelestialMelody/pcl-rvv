"""从用户已合法取得的 SemanticKITTI 文件准备可复核的本地运行配置。

脚本不下载、不复制也不修改原始 `.bin/.label`。调用者必须显式选择帧；输出
manifest 和本地 YAML 均使用原子 no-replace，公共 unavailable 配置保持不变。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import struct
import tempfile
from typing import Any, Iterable, Mapping

import yaml


E2E_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATASET_TEMPLATE = E2E_ROOT / "apps/lidar_ground_cluster/config/datasets/semantickitti-v1.yaml"
DEFAULT_EXPERIMENT_TEMPLATE = E2E_ROOT / "apps/lidar_ground_cluster/config/experiments/semantickitti-standard.yaml"
_FRAME_ID = re.compile(r"^([0-9]{2})/([0-9]{6})$")


class PreparationError(ValueError):
    """真实子集无法形成可信、可运行身份时的关闭式失败。"""


def _canonical_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _mapping_from_template(path: Path) -> tuple[set[int], set[int], set[int], dict[str, Any]]:
    try:
        config = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise PreparationError(f"cannot read dataset template: {error}") from error
    if not isinstance(config, dict) or config.get("adapter") != "semantickitti":
        raise PreparationError("dataset template is not a SemanticKITTI config")
    mapping = config.get("label_mapping")
    if not isinstance(mapping, Mapping):
        raise PreparationError("dataset template is missing label_mapping")
    try:
        ground = set(mapping["ground"])
        obstacle = set(mapping["obstacle"])
        ignore = set(mapping["ignore"])
    except (KeyError, TypeError) as error:
        raise PreparationError("dataset template label mapping is incomplete") from error
    if not ground or not obstacle or ground & obstacle or ground & ignore or obstacle & ignore:
        raise PreparationError("dataset template label mapping must be disjoint with non-empty ground/obstacle")
    return ground, obstacle, ignore, config


def _inside(root: Path, candidate: Path) -> bool:
    try:
        candidate.relative_to(root)
        return candidate != root
    except ValueError:
        return False


def _frame_record(root: Path, frame_id: str, known_labels: set[int]) -> dict[str, Any]:
    match = _FRAME_ID.fullmatch(frame_id)
    if match is None:
        raise PreparationError(f"frame id must be two-digit sequence/six-digit frame: {frame_id!r}")
    sequence, frame = match.groups()
    point_rel = Path(f"sequences/{sequence}/velodyne/{frame}.bin")
    label_rel = Path(f"sequences/{sequence}/labels/{frame}.label")
    point_path = (root / point_rel).resolve()
    label_path = (root / label_rel).resolve()
    if not _inside(root, point_path) or not _inside(root, label_path):
        raise PreparationError(f"frame path escapes the data root: {frame_id}")
    if not point_path.is_file() or not label_path.is_file():
        raise PreparationError(f"frame is missing the paired .bin/.label: {frame_id}")
    point_size = point_path.stat().st_size
    label_size = label_path.stat().st_size
    if point_size == 0 or point_size % 16 or label_size % 4 or point_size // 16 != label_size // 4:
        raise PreparationError(f"frame byte length or point/label cardinality is inconsistent: {frame_id}")

    point_bytes = point_path.read_bytes()
    label_bytes = label_path.read_bytes()
    for offset in range(0, len(point_bytes), 16):
        if not all(math.isfinite(value) for value in struct.unpack_from("<ffff", point_bytes, offset)):
            raise PreparationError(f"frame contains a non-finite point record: {frame_id}")
    for offset in range(0, len(label_bytes), 4):
        semantic = struct.unpack_from("<I", label_bytes, offset)[0] & 0xFFFF
        if semantic not in known_labels:
            raise PreparationError(f"frame contains an unmapped semantic label {semantic}: {frame_id}")

    point_sha = _sha256_bytes(point_bytes)
    label_sha = _sha256_bytes(label_bytes)
    source_sha = _sha256_bytes(_canonical_bytes({"pcd": point_sha, "truth": label_sha}))
    return {
        "frame_id": frame_id,
        "sequence": sequence,
        "point_file": point_rel.as_posix(),
        "label_file": label_rel.as_posix(),
        "point_sha256": point_sha,
        "label_sha256": label_sha,
        "source_sha256": source_sha,
    }


def build_manifest(root: Path, frame_ids: Iterable[str],
                   dataset_template: Path = DEFAULT_DATASET_TEMPLATE) -> dict[str, Any]:
    """扫描显式选择的真实帧并返回 validator 可独立重算的 manifest。"""

    root = Path(root).expanduser().resolve()
    if not root.is_dir():
        raise PreparationError("SemanticKITTI data root does not exist or is not a directory")
    selected = tuple(frame_ids)
    if not selected:
        raise PreparationError("at least one explicit --frame is required")
    if len(set(selected)) != len(selected):
        raise PreparationError("frame selection cannot contain duplicates")
    ground, obstacle, ignore, template = _mapping_from_template(dataset_template)
    frames = [_frame_record(root, frame_id, ground | obstacle | ignore)
              for frame_id in sorted(selected)]
    manifest_hash = _sha256_bytes(_canonical_bytes({"frames": frames}))
    return {
        "schema_version": 1,
        "dataset_id": template["dataset_id"],
        "frame_count": len(frames),
        "input_manifest_sha256": manifest_hash,
        "frames": frames,
    }


def _atomic_write_new(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.tmp-", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary, path)
        except FileExistsError as error:
            raise PreparationError(f"refusing to overwrite existing output: {path}") from error
    finally:
        temporary.unlink(missing_ok=True)


def _config_payloads(dataset_template: Path, experiment_template: Path,
                     manifest: Mapping[str, Any], manifest_relative: str,
                     dataset_config_path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        dataset = yaml.safe_load(Path(dataset_template).read_text(encoding="utf-8"))
        experiment = yaml.safe_load(Path(experiment_template).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise PreparationError(f"cannot read config template: {error}") from error
    if not isinstance(dataset, dict) or not isinstance(experiment, dict):
        raise PreparationError("config template top level must be an object")
    dataset = dict(dataset)
    dataset["data_availability"] = "available"
    dataset["frame_manifest"] = manifest_relative
    dataset["input_manifest_sha256"] = manifest["input_manifest_sha256"]
    experiment = dict(experiment)
    experiment["dataset_config"] = f"datasets/{dataset_config_path.name}"
    return dataset, experiment


def prepare_subset(*, root: Path, frame_ids: Iterable[str], manifest_path: Path,
                   dataset_config_path: Path, experiment_config_path: Path,
                   dataset_template: Path = DEFAULT_DATASET_TEMPLATE,
                   experiment_template: Path = DEFAULT_EXPERIMENT_TEMPLATE) -> dict[str, Any]:
    """生成 manifest 与本地配置；任一输出已存在时不写入任何目标。"""

    root = Path(root).expanduser().resolve()
    manifest_path = Path(manifest_path).expanduser().resolve()
    dataset_config_path = Path(dataset_config_path).expanduser().resolve()
    experiment_config_path = Path(experiment_config_path).expanduser().resolve()
    outputs = (manifest_path, dataset_config_path, experiment_config_path)
    if any(path.exists() for path in outputs):
        existing = next(path for path in outputs if path.exists())
        raise PreparationError(f"refusing to overwrite existing output: {existing}")
    if not _inside(root, manifest_path):
        raise PreparationError("manifest must be written inside the SemanticKITTI data root")
    if dataset_config_path.parent.name != "datasets" or experiment_config_path.parent.name != "experiments":
        raise PreparationError("local YAML files must live in config/datasets and config/experiments respectively")
    if dataset_config_path.parent.parent != experiment_config_path.parent.parent:
        raise PreparationError("dataset/experiment local YAML files must share the same config root")

    manifest = build_manifest(root, frame_ids, dataset_template)
    manifest_relative = manifest_path.relative_to(root).as_posix()
    dataset, experiment = _config_payloads(
        dataset_template, experiment_template, manifest, manifest_relative,
        dataset_config_path)
    payloads = (
        (manifest_path, json.dumps(manifest, ensure_ascii=False, sort_keys=True,
                                   indent=2, allow_nan=False).encode("utf-8") + b"\n"),
        (dataset_config_path, yaml.safe_dump(dataset, allow_unicode=True,
                                             sort_keys=False).encode("utf-8")),
        (experiment_config_path, yaml.safe_dump(experiment, allow_unicode=True,
                                                sort_keys=False).encode("utf-8")),
    )
    created: list[Path] = []
    try:
        for path, data in payloads:
            _atomic_write_new(path, data)
            created.append(path)
    except Exception:
        for path in created:
            path.unlink(missing_ok=True)
        raise
    return {
        "status": "prepared",
        "dataset_id": manifest["dataset_id"],
        "frame_count": manifest["frame_count"],
        "input_manifest_sha256": manifest["input_manifest_sha256"],
        "manifest_path": str(manifest_path),
        "dataset_config_path": str(dataset_config_path),
        "experiment_config_path": str(experiment_config_path),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="generate a local runnable identity for legally obtained SemanticKITTI frames")
    parser.add_argument("--root", type=Path,
                        default=Path(os.environ["SEMANTICKITTI_ROOT"])
                        if os.environ.get("SEMANTICKITTI_ROOT") else None)
    parser.add_argument("--frame", action="append", required=True,
                        help="pass a two-digit sequence/six-digit frame repeatedly, for example 00/000000")
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--dataset-config", type=Path,
                        default=E2E_ROOT / "apps/lidar_ground_cluster/config/datasets/semantickitti-local.yaml")
    parser.add_argument("--experiment-config", type=Path,
                        default=E2E_ROOT / "apps/lidar_ground_cluster/config/experiments/semantickitti-local.yaml")
    args = parser.parse_args()
    if args.root is None:
        parser.error("--root or SEMANTICKITTI_ROOT is required")
    manifest = args.manifest or args.root / "manifests/semantickitti-real-subset.json"
    try:
        result = prepare_subset(
            root=args.root, frame_ids=args.frame, manifest_path=manifest,
            dataset_config_path=args.dataset_config,
            experiment_config_path=args.experiment_config)
    except (OSError, PreparationError) as error:
        parser.error(str(error))
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
