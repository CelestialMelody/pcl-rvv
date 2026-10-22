"""app-local 运行合同的共享原语。

本文件做什么：集中其它 runtime 模块共用的错误类型、规范 JSON 字节、SHA-256 与位姿
校验原语，避免每个职责模块各复制一份。这里不含 dataset/experiment 语义，也不导入
其它 runtime 模块，因此它是依赖图的叶子。

证据边界：只做确定性格式与形状校验，不调用 PCL，不产生性能结论。
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Mapping


# 应用根目录：``runtime`` 包的父目录，用于解析 ``config/schema/`` 与 fixture 路径。
APP_ROOT = Path(__file__).resolve().parents[1]

# 冻结的异常样本 case 顺序；config schema、frame manifest 校验和 fixture 生成共用同一序列。
FROZEN_CASES = (
    "correct",
    "outlier",
    "dropout",
    "planar-non-collinear",
    "collinear",
    "coincident",
)


class ContractError(ValueError):
    """表示可归类为 ``contract_error`` 的确定性输入错误。"""

    category = "contract_error"


def fail(message: str) -> ContractError:
    """构造 ``ContractError``；调用处统一写成 ``raise fail(...)``。"""

    return ContractError(message)


def canonical_json_bytes(value: object) -> bytes:
    """按身份合同生成无空白、键排序且禁止非有限数的 UTF-8 JSON。"""

    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise fail(f"value is not canonical JSON: {error}") from error


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha256_file(path: Path) -> str:
    try:
        return sha256_bytes(Path(path).read_bytes())
    except OSError as error:
        raise fail(f"cannot read file for SHA-256: {path}: {error}") from error


def reject_non_finite(value: object, location: str = "$") -> None:
    """递归拒绝非有限浮点数；boolean 按原合同不算 number，因此直接放行。"""

    if isinstance(value, bool):
        return
    if isinstance(value, float) and not math.isfinite(value):
        raise fail(f"non-finite number at {location}")
    if isinstance(value, Mapping):
        for key, child in value.items():
            reject_non_finite(child, f"{location}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            reject_non_finite(child, f"{location}[{index}]")


def validate_pose(
    value: object,
    field_name: str,
    *,
    allow_null: bool = False,
) -> tuple[float, ...] | None:
    """校验 16 元素 row-major（行优先）刚体齐次矩阵，不自动修复输入。"""

    if value is None:
        if allow_null:
            return None
        raise fail(f"{field_name} must not be null")
    if not isinstance(value, (list, tuple)) or len(value) != 16:
        raise fail(f"{field_name} must be a flat array of exactly 16 numbers")
    numbers: list[float] = []
    for index, item in enumerate(value):
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise fail(f"{field_name}[{index}] must be a number, not boolean or nested data")
        number = float(item)
        if not math.isfinite(number):
            raise fail(f"{field_name}[{index}] must be finite")
        numbers.append(number)
    if any(abs(numbers[12 + index]) > 1e-6 for index in range(3)) or abs(numbers[15] - 1.0) > 1e-6:
        raise fail(f"{field_name} has an invalid homogeneous last row")

    rotation = [numbers[0:3], numbers[4:7], numbers[8:11]]
    frobenius_sq = 0.0
    for row in range(3):
        for column in range(3):
            dot = sum(rotation[k][row] * rotation[k][column] for k in range(3))
            target = 1.0 if row == column else 0.0
            frobenius_sq += (dot - target) ** 2
    determinant = (
        rotation[0][0] * (rotation[1][1] * rotation[2][2] - rotation[1][2] * rotation[2][1])
        - rotation[0][1] * (rotation[1][0] * rotation[2][2] - rotation[1][2] * rotation[2][0])
        + rotation[0][2] * (rotation[1][0] * rotation[2][1] - rotation[1][1] * rotation[2][0])
    )
    if math.sqrt(frobenius_sq) > 1e-5:
        raise fail(f"{field_name} rotation is not orthogonal")
    if abs(determinant - 1.0) > 1e-5:
        raise fail(f"{field_name} rotation determinant is not +1")
    return tuple(numbers)


def validate_result_pose(status: str, estimated_pose: object) -> tuple[float, ...] | None:
    """成功必须带合法位姿；任何失败状态必须显式输出 null。"""

    if status == "estimated":
        return validate_pose(estimated_pose, "estimated_pose")
    if estimated_pose is not None:
        raise fail("failed result estimated_pose must be null")
    return None
