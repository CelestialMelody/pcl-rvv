"""PCD/TSV 输入解析。

本文件做什么：严格解析 Phase 1 确定性 fixture 使用的 dense XYZ ASCII PCD 与 provided
三列 TSV 对应关系（query_index / match_index / squared_distance）。TSV 解析会用点坐标
重算平方距离并与声明值比较，不让文本声明的距离直接进入算法。

消费者：provided pipeline 的输入准备与 Phase 5 的 argv/输入准备路径、app-local unittest。

证据边界：只证明输入解析与距离单位（m²）合同，不证明 PCL 估计结果、RVV 命中或性能。
"""

from __future__ import annotations

import math
from pathlib import Path
import re
from typing import Sequence

from .contract_primitives import fail

_INDEX_RE = re.compile(r"^(0|[1-9][0-9]*)$")


def load_ascii_xyz_pcd(path: Path) -> tuple[tuple[float, float, float], ...]:
    """读取 Phase 1 确定性 fixture 使用的 dense XYZ ASCII PCD。"""

    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except UnicodeDecodeError as error:
        raise fail(f"PCD is not UTF-8: {path}") from error
    except OSError as error:
        raise fail(f"cannot read PCD {path}: {error}") from error
    data_index = next((i for i, line in enumerate(lines) if line.strip().upper() == "DATA ASCII"), None)
    if data_index is None:
        raise fail(f"PCD must use DATA ascii: {path}")
    header: dict[str, list[str]] = {}
    for line in lines[:data_index]:
        parts = line.strip().split()
        if parts and not parts[0].startswith("#"):
            header[parts[0].upper()] = parts[1:]
    if header.get("FIELDS") != ["x", "y", "z"] or header.get("TYPE") != ["F", "F", "F"]:
        raise fail(f"PCD must contain exactly float x/y/z fields: {path}")
    if header.get("SIZE") != ["4", "4", "4"]:
        raise fail(f"PCD SIZE must be 4 4 4 for PointXYZ float: {path}")
    if header.get("COUNT") != ["1", "1", "1"]:
        raise fail(f"PCD COUNT must be 1 1 1 for PointXYZ: {path}")
    try:
        declared = int(header["POINTS"][0])
        width = int(header["WIDTH"][0])
        height = int(header["HEIGHT"][0])
    except (KeyError, IndexError, ValueError) as error:
        raise fail(f"PCD has invalid POINTS, WIDTH, or HEIGHT: {path}") from error
    if width < 0 or width != declared:
        raise fail(f"PCD WIDTH must equal POINTS for an unorganized dense cloud: {path}")
    if height != 1:
        raise fail(f"PCD HEIGHT must equal 1 for an unorganized dense cloud: {path}")
    if width * height != declared:
        raise fail(f"PCD WIDTH * HEIGHT must equal POINTS: {path}")
    points: list[tuple[float, float, float]] = []
    for line_number, line in enumerate(lines[data_index + 1 :], start=data_index + 2):
        columns = line.split()
        if len(columns) != 3:
            raise fail(f"PCD line {line_number} must contain exactly x y z")
        try:
            point = tuple(float(column) for column in columns)
        except ValueError as error:
            raise fail(f"PCD line {line_number} contains a non-number") from error
        if not all(math.isfinite(item) for item in point):
            raise fail(f"PCD line {line_number} contains a non-finite coordinate")
        points.append(point)  # type: ignore[arg-type]
    if len(points) != declared:
        raise fail(f"PCD POINTS count does not match data rows: {path}")
    return tuple(points)


def parse_provided_tsv(
    path: Path,
    source_points: Sequence[tuple[float, float, float]],
    target_points: Sequence[tuple[float, float, float]],
    *,
    distance_tolerance_m2: float,
    min_correspondences: int,
) -> tuple[tuple[int, int, float], ...]:
    """严格解析 provided 对应关系，并用点坐标重算 m^2 距离。"""

    if not math.isfinite(distance_tolerance_m2) or distance_tolerance_m2 < 0:
        raise fail("distance_tolerance_m2 must be finite and non-negative")
    if min_correspondences < 16:
        raise fail("min_correspondences must be at least 16")
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except UnicodeDecodeError as error:
        raise fail(f"provided TSV must be UTF-8: {path}") from error
    except OSError as error:
        raise fail(f"cannot read provided TSV {path}: {error}") from error
    rows: list[tuple[int, int, float]] = []
    seen_queries: set[int] = set()
    previous_query = -1
    for line_number, line in enumerate(lines, start=1):
        columns = line.split("\t")
        if len(columns) != 3:
            raise fail(f"provided TSV line {line_number} must contain exactly three tab-separated columns")
        if _INDEX_RE.fullmatch(columns[0]) is None or _INDEX_RE.fullmatch(columns[1]) is None:
            raise fail(f"provided TSV line {line_number} has an invalid index")
        query, match = int(columns[0]), int(columns[1])
        try:
            declared_distance = float(columns[2])
        except ValueError as error:
            raise fail(f"provided TSV line {line_number} has an invalid squared distance") from error
        if not math.isfinite(declared_distance) or declared_distance < 0:
            raise fail(f"provided TSV line {line_number} squared distance must be finite and non-negative")
        if query >= len(source_points) or match >= len(target_points):
            raise fail(f"provided TSV line {line_number} index is out of bounds")
        if query in seen_queries or query <= previous_query:
            raise fail(f"provided TSV line {line_number} query index is duplicate or not ascending")
        seen_queries.add(query)
        previous_query = query
        source = source_points[query]
        target = target_points[match]
        recomputed = sum((source[axis] - target[axis]) ** 2 for axis in range(3))
        if abs(recomputed - declared_distance) > distance_tolerance_m2:
            raise fail(
                f"provided TSV line {line_number} squared distance mismatch: "
                f"declared={declared_distance:.17g}, recomputed={recomputed:.17g}"
            )
        rows.append((query, match, declared_distance))
    if len(rows) < min_correspondences:
        raise fail(
            f"provided TSV has {len(rows)} correspondences; at least {min_correspondences} are required"
        )
    return tuple(rows)
