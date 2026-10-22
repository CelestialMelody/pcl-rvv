"""GroundCluster 板卡部署 argv。

本文件做什么：生成板卡部署使用的 argv，承接原
``scripts/generate_evidence_manifest.py::prepare_deployment`` 对 ``_cpp_arguments`` 的直接调用与
PCD/truth 路径改写；业务参数与 ``argument_expansion.expand_arguments_data`` 逐项一致，仅把
timing mode 固定为 ``performance``。

本文件是该应用板卡 argv 的 app-local 真相源，不导入 ``runner``。

证据边界：只证明 argv 形状；不运行板卡，不证明 RVV 命中或性能。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from .argument_expansion import expand_arguments_data
from .contract_primitives import fail

# --------------------------------------------------------------------------------------
# 职责 5：板卡 argv
# --------------------------------------------------------------------------------------


def build_board_arguments_data(
    resolved: Any, manifest_path: Path, frame: Mapping[str, Any], side: str,
) -> list[str]:
    """生成板卡 argv：业务参数与 ``expand_arguments_data`` 逐项一致。"""

    if side not in {"baseline", "candidate"}:
        raise fail(f"board side is invalid: {side!r}")
    return expand_arguments_data(resolved, manifest_path, frame, "performance")
