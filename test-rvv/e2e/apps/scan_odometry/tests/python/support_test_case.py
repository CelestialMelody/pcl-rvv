"""ScanOdometry app-local 单元测试的本地辅助函数。

辅助函数只负责准备临时文件和复制字典，不复刻被测校验逻辑。每个测试通过
``apps.scan_odometry.runtime`` 包拆分后的公开模块观察行为：

- ``runtime.contract_primitives``：``ContractError`` 与位姿合同原语；
- ``runtime.config_schema``：dataset/experiment schema 与字段登记；
- ``runtime.frame_manifest``：manifest、文件身份与派生 SHA-256；
- ``runtime.input_parsing``：ASCII XYZ PCD 与 provided TSV；
- ``runtime.output_contract``：严格 JSONL、真值误差与 Phase 4 输出校验；
- ``runtime.fixture_generator``：确定性合成 fixture。

导入路径约定：本模块把 **E2E 根**（而非应用目录）加入 ``sys.path``，因为 ``apps.<app_id>.runtime``
才是 Phase 5 共享 loader 与 `runtime_adapter.py`（Phase 5B 已创建）实际使用的静态导入路径。这样
单元测试覆盖的就是 adapter 真实的导入方式，而不是一个只在测试进程里成立的临时路径。各测试模块必须先导入本模块，再导入
``apps.scan_odometry.runtime``。
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import sys
import unittest

import yaml


APP_ROOT = Path(__file__).resolve().parents[2]
E2E_ROOT = Path(__file__).resolve().parents[4]
if str(E2E_ROOT) not in sys.path:
    sys.path.insert(0, str(E2E_ROOT))


class ScanOdometryTestCase(unittest.TestCase):
    """提供正式 Phase 1 配置的独立副本，避免测试修改仓库资产。"""

    def load_yaml(self, relative_path: str) -> dict:
        value = yaml.safe_load((APP_ROOT / relative_path).read_text(encoding="utf-8"))
        self.assertIsInstance(value, dict)
        return value

    def dataset_config(self) -> dict:
        return deepcopy(self.load_yaml("config/datasets/synthetic-standard.yaml"))

    def experiment_config(self, mode: str) -> dict:
        name = "provided-standard.yaml" if mode == "provided" else "pcl-icp-standard.yaml"
        return deepcopy(self.load_yaml(f"config/experiments/{name}"))


def write_ascii_pcd(path: Path, points: list[tuple[float, float, float]]) -> None:
    """写入最小 ASCII PCD；值由测试直接给出，不调用生产生成器。"""

    header = (
        "# .PCD v0.7 - Point Cloud Data file format\n"
        "VERSION 0.7\n"
        "FIELDS x y z\n"
        "SIZE 4 4 4\n"
        "TYPE F F F\n"
        "COUNT 1 1 1\n"
        f"WIDTH {len(points)}\n"
        "HEIGHT 1\n"
        "VIEWPOINT 0 0 0 1 0 0 0\n"
        f"POINTS {len(points)}\n"
        "DATA ascii\n"
    )
    body = "".join(f"{x:.9g} {y:.9g} {z:.9g}\n" for x, y, z in points)
    path.write_text(header + body, encoding="utf-8")
