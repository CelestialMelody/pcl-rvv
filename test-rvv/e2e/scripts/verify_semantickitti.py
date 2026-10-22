"""Fail-closed SemanticKITTI subset validator for metadata and tiny fixtures."""

from __future__ import annotations

import argparse
import hashlib
import math
from pathlib import Path
import struct
import sys
import json
from typing import Any

import yaml


class ValidationError(ValueError):
    pass


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def validate_dataset(config_path: Path, root: Path) -> dict[str, int]:
    config = yaml.safe_load(Path(config_path).read_text(encoding="utf-8"))
    if not isinstance(config, dict) or config.get("adapter") != "semantickitti":
        raise ValidationError("config must declare the semantickitti adapter")
    if config.get("data_availability") == "unavailable":
        raise ValidationError("public data config has no real manifest yet; validation is not allowed")
    if Path(root) == Path() or not root.is_dir():
        raise ValidationError("data root is empty, does not exist or is not a directory")
    mapping = config.get("label_mapping", {})
    ground, obstacle, ignore = (set(mapping.get(k, [])) for k in ("ground", "obstacle", "ignore"))
    if not ground or not obstacle or ground & obstacle or ground & ignore or obstacle & ignore:
        raise ValidationError("label_mapping must be disjoint and non-empty")
    manifest_name = config.get("frame_manifest")
    if not isinstance(manifest_name, str) or not manifest_name:
        raise ValidationError("frame_manifest is missing")
    root = Path(root).resolve()
    manifest_path = (root / manifest_name).resolve()
    if root not in manifest_path.parents or not manifest_path.is_file():
        raise ValidationError("frame manifest is missing or escapes the data root")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValidationError(f"frame manifest cannot be parsed: {error}") from error
    if (not isinstance(manifest, dict) or manifest.get("schema_version") != 1 or
            manifest.get("dataset_id") != config.get("dataset_id") or
            manifest.get("input_manifest_sha256") != config.get("input_manifest_sha256")):
        raise ValidationError("frame manifest identity and config are inconsistent")
    frames = manifest.get("frames")
    if not isinstance(frames, list) or not frames:
        raise ValidationError("frames cannot be empty")
    if manifest.get("frame_count") != len(frames):
        raise ValidationError("frame_count and frames are inconsistent")
    manifest_bytes = (json.dumps({"frames": frames}, sort_keys=True, separators=(",", ":")) + "\n").encode()
    if hashlib.sha256(manifest_bytes).hexdigest() != config.get("input_manifest_sha256"):
        raise ValidationError("frame manifest SHA-256 mismatch")
    for frame in frames:
        point_path = (root / frame["point_file"]).resolve()
        label_path = (root / frame["label_file"]).resolve()
        if root not in point_path.parents or root not in label_path.parents:
            raise ValidationError("frame path escapes the data root")
        if not point_path.is_file() or not label_path.is_file():
            raise ValidationError("frame file is missing")
        point_bytes, label_bytes = point_path.read_bytes(), label_path.read_bytes()
        if len(point_bytes) % 16 or len(label_bytes) % 4 or len(point_bytes) // 16 != len(label_bytes) // 4:
            raise ValidationError("byte length or point/label count mismatch")
        point_sha = hashlib.sha256(point_bytes).hexdigest()
        label_sha = hashlib.sha256(label_bytes).hexdigest()
        if point_sha != frame["point_sha256"] or label_sha != frame["label_sha256"]:
            raise ValidationError("frame SHA-256 mismatch")
        source_bytes = (json.dumps(
            {"pcd": point_sha, "truth": label_sha},
            sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        if hashlib.sha256(source_bytes).hexdigest() != frame.get("source_sha256"):
            raise ValidationError("frame combined source SHA-256 mismatch")
        for offset in range(0, len(point_bytes), 16):
            if not all(math.isfinite(value) for value in struct.unpack_from("<ffff", point_bytes, offset)):
                raise ValidationError("point record contains a non-finite value")
        known_labels = ground | obstacle | ignore
        for offset in range(0, len(label_bytes), 4):
            semantic = struct.unpack_from("<I", label_bytes, offset)[0] & 0xffff
            if semantic not in known_labels:
                raise ValidationError("frame label is not covered by label_mapping")
    return {"frames": len(frames)}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="fail-closed SemanticKITTI subset validator for metadata and tiny fixtures")
    parser.add_argument("config", type=Path, help="local SemanticKITTI dataset YAML")
    parser.add_argument("root", type=Path, help="legally obtained data root")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        print(validate_dataset(args.config, args.root))
        return 0
    except (OSError, KeyError, yaml.YAMLError, ValidationError) as error:
        print(f"validation failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
