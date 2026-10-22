# 数据源说明

本文说明当前 E2E 测试实际使用哪些数据、这些数据如何生成、一条数据由哪些字段构成，
以及阅读 evaluation 时会反复出现的几个数据概念。真实 SemanticKITTI 目前只是**未来工作**，
不参与任何当前结论。

## 1. 术语：帧（frame）与相关概念

LiDAR（激光雷达）点云处理按“帧”组织。一帧就是**一次采集得到的、带时间戳的一组点**，
在这一套 harness 里对应一个输入文件和一条运行记录。

| 术语 | 中文含义 | 在当前 harness 中的具体形式 |
| --- | --- | --- |
| frame（帧） | 一次采集的点云单元 | GroundCluster 是 `frame-0000`；ScanOdometry 是 `pair-000000` |
| frame pair（帧对） | 两帧配对后用于配准的输入 | ScanOdometry 的 source/target 两个点云加一份 correspondence（对应关系） |
| case（用例标签） | 该帧刻意构造的退化/正常类型 | `correct`、`outlier`、`dropout`、`collinear` 等 |
| mode（应用模式） | 同一应用的不同算法入口 | ScanOdometry 的 `provided` 与 `pcl_icp` |
| profile（规模档案） | 数据规模档位 | `smoke`（5 帧）、`standard`（30 帧）、`stress`（100 帧） |
| scene family（场景族） | 合成帧里注入的几何要素 | `horizontal_ground`、`box`、`cylinder`、`vehicle` 等 |
| dataset（数据集） | 帧清单 + 配置 + 输入根 | `synthetic-v1`、`scan-odometry-synthetic-standard` |
| manifest（清单） | 逐帧登记哈希和真值的索引文件 | `frame_manifest.json` / `frame-manifest.json` |
| sequence_index | 帧在清单中的序号 | GroundCluster 为 0–4；ScanOdometry 为 0–11 |
| truth（真值） | 该帧的正确答案 | 逐点地面/实例标签，或帧对的真实位姿 |

“帧”在这里**不是**视频帧，也不表示时间上连续的一段流。当前所有输入都是离线单帧或单帧对，
没有跨帧的轨迹、时间同步或运动补偿；ScanOdometry 的 `sequence_index` 只是清单序号，
不是轨迹时间。

## 2. 当前有哪些数据

仓库当前存在三类输入。它们的规模、用途和证据边界完全不同，不能混为一谈。

| 数据 | 位置 | 规模 | 用途 | 能否支持性能结论 |
| --- | --- | --- | --- | --- |
| GroundCluster 合成点云 | `data/generated/synthetic-v1`、`data/generated/synthetic-standard` | 5 帧 / 30 帧 | 应用级 correctness | 否 |
| ScanOdometry 合成帧对 | `apps/scan_odometry/data/fixtures/synthetic-standard` | 12 个帧对（6 case × 2 mode） | 配准 correctness | 否 |
| SemanticKITTI 格式夹具 | `apps/lidar_ground_cluster/data/fixtures/semantickitti-v1` | 1 帧、2 个点 | adapter 格式合同 | 否 |
| 真实 SemanticKITTI | 不随仓库分发 | 未取得 | 未来工作 | 未开始 |

`data/generated/` 下的合成数据被 Git 忽略，不进入提交；`apps/*/data/fixtures/` 下的小夹具
可以提交。`synthetic-stress`（100 帧）的配置已定义，但当前磁盘上没有生成它的输出。

## 3. 一条数据由什么构成

### 3.1 GroundCluster：一帧

每一帧由三个文件加一条清单记录组成。

点云文件 `data/generated/synthetic-v1/frames/frame-0000.pcd` 是 little-endian
（小端字节序）二进制 PCD，字段为 `x y z intensity` 四个 float：

```
VERSION .7
FIELDS x y z intensity
SIZE 4 4 4 4
TYPE F F F F
COUNT 1 1 1 1
WIDTH 221
HEIGHT 1
VIEWPOINT 0 0 0 1 0 0 0
POINTS 221
DATA binary
```

真值文件 `truth/frame-0000.truth.json` 与点云**逐点对齐**，关键字段：

| 字段 | 含义 |
| --- | --- |
| `point_count` | 点数，必须与 PCD 的 `POINTS` 一致 |
| `finite[]` | 逐点是否有限；用于验证非有限点清理 |
| `ground_label[]` | 逐点是否地面（0/1） |
| `instance_id[]` | 逐点所属实例编号，0 表示不属于任何障碍物实例 |
| `seed`、`generator_version`、`profile` | 生成身份，用于确认数据可重建 |

清单文件 `data/generated/synthetic-v1/frame_manifest.json` 为每一帧登记：

| 字段 | 含义 |
| --- | --- |
| `frame_id` | 帧标识，如 `frame-0000` |
| `pcd` / `truth` | 相对数据根的两个文件路径 |
| `pcd_sha256` / `truth_sha256` / `source_sha256` | 文件字节哈希与组合身份哈希 |
| `point_count`、`ground_count`、`obstacle_count` | 点数与类别计数 |
| `nonfinite_indices` | 被刻意注入的非有限点下标 |
| `scene_families` | 该帧注入了哪些场景族 |
| `seed`、`profile` | 生成身份 |

`source_sha256` 是帧身份：应用运行时用命令行传入它，并重算比对；对不上就报错而不是继续跑。
板卡测量同样用它确认“应用输出确实来自这次部署的输入”。

### 3.2 ScanOdometry：一个帧对

ScanOdometry 的“帧”实际是**帧对**，`frame_id` 直接写成 `pair-000000`。一个帧对包含：

- `clouds/<case>-source.pcd` 与 `clouds/<case>-target.pcd`：两个 ASCII PCD，各 20 个点，
  字段只有 `x y z`；
- `correspondences/<case>.tsv`：provided 模式使用的对应关系表，每行三列
  `query_index	match_index	squared_distance`，索引必须升序且不重复；
- 清单 `frame-manifest.json` 中的一条记录。

清单记录除了与 GroundCluster 类似的身份哈希，还多出：

| 字段 | 含义 |
| --- | --- |
| `frame_pair_id` | 帧对身份，形如 `<dataset>:<序号>:<source>-><target>` |
| `mode` | 该记录属于 `provided` 还是 `pcl_icp` |
| `sequence_index` | 清单序号 0–11 |
| `case_tags` | 该帧对的用例标签 |
| `truth_pose` | 4×4 行主序真实位姿，correctness 用它算旋转/平移误差 |
| `correspondence_tsv`、`correspondence_sha256` | 仅 `provided` 模式有 |

同一个 case 的 source/target PCD **在两种 mode 之间复用同一份字节**，但拥有独立的
`sequence_index`、`frame_pair_id` 和 `source_sha256`。这是刻意设计：两种 mode 的差异必须
来自算法路径，而不是来自输入不同。

### 3.3 SemanticKITTI 格式夹具

`apps/lidar_ground_cluster/data/fixtures/semantickitti-v1/` 是一个极小的人工夹具：
`velodyne/000000.bin` 只有 32 字节（2 个点，每点 4 个 float），`labels/000000.label`
只有 8 字节（2 个 uint32，低 16 位是语义标签、高 16 位是实例编号）。当前内容是
标签 40（地面）与 1（障碍物，实例 7）。

它只验证 little-endian 点记录解析、标签位拆分、类别映射、基数和哈希合同。
它**不来源于真实 SemanticKITTI**，也不能支持数据集质量或性能结论。

## 4. 数据如何生成

### 4.1 GroundCluster 合成点云

`scripts/generate_synthetic.py` 只用 Python 标准库，按固定 seed 生成 little-endian 二进制 PCD、
逐点真值、数据集元数据和帧清单。三个规模档案：

| profile | dataset id | 帧数 | 每帧点数范围 |
| --- | --- | ---: | ---: |
| `smoke` | `synthetic-v1` | 5 | 220–320 |
| `standard` | `synthetic-standard` | 30 | 220–340 |
| `stress` | `synthetic-stress` | 100 | 220–360 |

每帧按索引和 seed 确定性地选择点数，再注入场景族：水平地面、斜坡、轻微起伏、箱体、圆柱、
车辆、稀疏目标、离群点、重复点和非有限点。生成器固定文件顺序、浮点编码、JSON 格式和
SHA-256，因此**相同 seed 与 profile 必须产生相同字节**。

生成 smoke 数据（`qemu_smoke`、`test_cpp` 会自动调用这一步）：

```bash
make -C test-rvv/e2e --no-print-directory prepare_synthetic_smoke APP_ID=lidar_ground_cluster
```

显式生成其它规模（写入被 Git 忽略的 `data/generated/`）：

```bash
python3 test-rvv/e2e/scripts/generate_synthetic.py \
  --seed 20260904 --profile standard \
  --output test-rvv/e2e/data/generated/synthetic-standard
```

### 4.2 ScanOdometry 合成帧对

`apps/scan_odometry/runtime/fixture_generator.py` 用固定 seed（配置中为 `20260920`）生成六类
case 的 source/target 点云、provided TSV，以及两种 mode 的帧对清单。六类 case 的构造方式是：

| case | 构造方式 | 期望行为 |
| --- | --- | --- |
| `correct` | 20 个随机点 + 刚体变换 | 正常估计出位姿 |
| `outlier` | 在 `correct` 基础上把 1 个目标点挪到远处 | 对应关系应被距离门禁拒绝或削弱 |
| `dropout` | 删掉每第 5 个对应关系（20 → 16 行） | 仍满足 `min_correspondences=16` |
| `planar-non-collinear` | 5×4 平面网格 | 协方差秩为 2，是退化边界 |
| `collinear` | 20 个点共线 | 协方差秩为 1，应判为 degenerate |
| `coincident` | 20 个点完全重合 | 协方差秩为 0，应判为 degenerate |

生成器**拒绝覆盖已存在目录**；要重建必须显式选择新的空目录并先比较字节，不能覆盖当前
正式 fixture。

### 4.3 SemanticKITTI 夹具

`scripts/create_semantickitti_fixture.py` 只用于维护上面那个人工小夹具。夹具配置使用
`SEMANTICKITTI_FIXTURE_ROOT`，自动测试会把它指向仓库内目录。

## 5. 真实 SemanticKITTI（未来工作）

真实数据不随仓库分发，当前也**没有**任何真实数据运行结果。要启用它，使用者必须先阅读并
接受 [SemanticKITTI 数据集条款](https://www.semantic-kitti.org/dataset.html)，自行取得数据，
再选择明确的 `sequence/frame`：

```bash
PYTHONPATH=test-rvv/e2e python3 test-rvv/e2e/scripts/prepare_semantickitti.py \
  --root <semantickitti-root> \
  --frame 00/000000 \
  --manifest <semantickitti-root>/manifests/pcl-rvv-e2e/frame_manifest.json \
  --dataset-config test-rvv/e2e/.local/semantickitti/config/datasets/dataset.yaml \
  --experiment-config test-rvv/e2e/.local/semantickitti/config/experiments/experiment.yaml
```

`--frame` 可重复传入。准备器要求两位 sequence 和六位 frame，逐一确认 `.bin` 与 `.label`
配对，只读计算每个文件、每帧组合和整份清单的 SHA-256，并以不可覆盖方式发布本地清单与配置；
它不会下载、复制或修改原始数据。

独立校验：

```bash
python3 test-rvv/e2e/scripts/verify_semantickitti.py \
  test-rvv/e2e/.local/semantickitti/config/datasets/dataset.yaml \
  <semantickitti-root>
```

公开的 `semantickitti-v1.yaml` 是 `data_availability: unavailable` 的**不可用哨兵模板**，
manifest 哈希是全零。只有本地准备器生成的真实 hash 配置、独立 validator（校验器）通过、
且对应构建/运行身份完整时，才能执行真实数据比较。把真实数据结论写成“已完成”属于越界。

## 6. 证据边界

- 以上数据全部是**合成或人工夹具**。它们能验证算法路径、身份合同和退化处理，
  不能代表真实点云的分布、规模或难度。
- 一帧只有几百个点（GroundCluster）或 20 个点（ScanOdometry）。这个规模下的计时
  不能外推到真实扫描、其它点数、其它点类型或其它硬件。
- 合成数据的确定性只证明**输入可重建**，不产生 PCL 算法、RVV 路径或性能结论。

## 7. 提交规则

可以提交生成器、公共配置、schema 和人工小夹具。不得提交真实数据、由固定 seed 可重建的
合成输出、个人数据根、许可证接受记录或运行日志。
