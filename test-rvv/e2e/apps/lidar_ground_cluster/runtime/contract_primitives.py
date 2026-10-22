"""GroundCluster app-local 运行合同的基础原语（依赖图叶子）。

本文件做什么：集中其它 runtime 模块共用的错误类型、应用/schema 根路径、冻结合同常量、
SHA-256 与「递归拒绝非有限浮点数」原语。它不导入同包其它模块，因此是依赖图的叶子。

导入约定：包内模块只用相对导入；禁止修改 ``sys.path``、
禁止 ``importlib`` / ``__import__`` 或顶层 ``runtime`` 绝对导入。本包不导入 ``runner``。

证据边界：只做确定性格式与形状校验；不调用 PCL，不证明 RVV 命中，也不产生性能结论。
"""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
import re
from typing import Mapping

APP_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_ROOT = APP_ROOT / "config/schema"

HEX64 = re.compile(r"[0-9a-f]{64}")
SAC_POLICY = "pcl_fixed_12345"
SAC_SEED = 12345
CAPABILITIES = {"required", "optional", "partial", "absent"}
METRIC_STATUSES = {"available", "not_available", "failed"}
FIXED_6_DECIMAL_ABS_TOLERANCE = 5.1e-7


class GroundClusterContractError(ValueError):
    """GroundCluster 配置、argv、输出或比较违反冻结合同时抛出。"""


def fail(message: str) -> GroundClusterContractError:
    return GroundClusterContractError(message)


def sha256_file(path: Path) -> str:
    """返回一个文件原始字节的 SHA-256（小写十六进制）。"""

    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def reject_non_finite(value: object, location: str = "$") -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise fail(f"config contains a non-finite number {location}")
    if isinstance(value, Mapping):
        for key, child in value.items():
            reject_non_finite(child, f"{location}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            reject_non_finite(child, f"{location}[{index}]")
