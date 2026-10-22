"""GroundCluster C++ argv 展开。

本文件做什么：把 resolved 配置与 frame 展开为 GroundCluster 二进制的命令行参数，承接原
``runner/execute.py::_cpp_arguments`` 的行为，包括 synthetic 与 SemanticKITTI 两种数据源的路径
解析和 root 逃逸检查。

本文件是该应用 argv 合同的 app-local 真相源，不导入 ``runner``。

证据边界：只证明 argv 形状与路径解析；不运行二进制，不证明 RVV 命中或性能。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping

from .contract_primitives import fail

# --------------------------------------------------------------------------------------
# 职责 2：argv 展开
# --------------------------------------------------------------------------------------


def _number_text(value: Any, name: str) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise fail(f"{name} must be a number")
    return str(value)


def expand_arguments_data(
    resolved: Any, manifest_path: Path, frame: Mapping[str, Any], timing_mode: str,
) -> list[str]:
    """展开 GroundCluster C++ argv（原 ``runner/execute.py::_cpp_arguments``）。"""

    algorithm = resolved.experiment["algorithm"]
    roi = algorithm["roi"]
    voxel = algorithm["voxel_grid"]
    sac = algorithm["sac"]
    clustering = algorithm["clustering"]
    semantic = resolved.dataset.get("adapter") == "semantickitti"
    root_env = resolved.dataset.get("root_env_var")
    configured_root = os.environ.get(str(root_env), "") if semantic else ""
    if semantic and not configured_root:
        raise fail("SemanticKITTI data root is not configured")
    input_root = Path(configured_root).resolve() if semantic else Path(manifest_path).parent
    pcd = (input_root / str(frame["pcd"])).resolve()
    truth = (input_root / str(frame["truth"])).resolve()
    if semantic and (input_root not in pcd.parents or input_root not in truth.parents):
        raise fail("SemanticKITTI frame path escapes the data root")
    if not pcd.is_file() or not truth.is_file():
        raise fail(f"frame input or truth file does not exist: {frame['frame_id']}")

    values: dict[str, str] = {
        "--pcd": str(pcd),
        "--truth": str(truth),
        "--dataset-id": str(resolved.dataset["dataset_id"]),
        "--frame-id": str(frame["frame_id"]),
        "--source-sha256": str(frame["source_sha256"]),
        "--truth-semantic": resolved.truth.semantic.value,
        "--truth-instance": resolved.truth.instance.value,
        "--roi-min-x": _number_text(roi["min_x"], "roi.min_x"),
        "--roi-max-x": _number_text(roi["max_x"], "roi.max_x"),
        "--roi-min-y": _number_text(roi["min_y"], "roi.min_y"),
        "--roi-max-y": _number_text(roi["max_y"], "roi.max_y"),
        "--roi-min-z": _number_text(roi["min_z"], "roi.min_z"),
        "--roi-max-z": _number_text(roi["max_z"], "roi.max_z"),
        "--leaf-size": _number_text(voxel["leaf_size"], "voxel_grid.leaf_size"),
        "--sac-model": str(sac["model"]),
        "--sac-method": str(sac["method"]),
        "--sac-distance-threshold": _number_text(
            sac["distance_threshold"], "sac.distance_threshold"),
        "--sac-max-iterations": _number_text(sac["max_iterations"], "sac.max_iterations"),
        # SAC 是 GroundCluster 的 app-local 算法合同；共享 ResolvedConfig 不携带它。
        "--sac-seed-policy": str(sac["seed_policy"]),
        "--cluster-tolerance": _number_text(clustering["tolerance"], "clustering.tolerance"),
        "--cluster-min-size": _number_text(clustering["min_size"], "clustering.min_size"),
        "--cluster-max-size": _number_text(clustering["max_size"], "clustering.max_size"),
        "--timing-mode": timing_mode,
        "--adapter": str(resolved.dataset["adapter"]),
    }
    if semantic:
        root = Path(configured_root)
        if not configured_root or not root.is_dir():
            raise fail("SemanticKITTI data root is empty, does not exist, or is not a directory")
        mapping = resolved.dataset["label_mapping"]
        values["--data-root"] = str(root.resolve())
        values["--point-sha256"] = str(frame["point_sha256"])
        values["--label-sha256"] = str(frame["label_sha256"])
        values["--ground-labels"] = ",".join(map(str, mapping["ground"]))
        values["--obstacle-labels"] = ",".join(map(str, mapping["obstacle"]))
        values["--ignore-labels"] = ",".join(map(str, mapping["ignore"]))
    arguments: list[str] = []
    for name, value in values.items():
        arguments.extend((name, value))
    return arguments
