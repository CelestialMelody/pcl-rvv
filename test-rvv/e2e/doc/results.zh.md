# 当前状态

本文是 E2E harness 的状态入口，只记录当前成立的结论，不保存历史运行流水账，
也不复制应用 evaluation 的证据表。

## 框架状态

- 构建模型：复用现有 baseline/RVV PCL install，并为每次应用构建创建新的 app/profile 目录。
- 默认应用：`lidar_ground_cluster`；第二应用 `scan_odometry` 有 `provided` 与 `pcl_icp` 两个 mode。
- 默认数据：确定性合成输入（GroundCluster 5 帧，ScanOdometry 每个 mode 3 个帧对）。
- QEMU：只用于 correctness、日志形状、binary 路径和 adapter comparator。
- 板卡：`board_run` 和 `board_run_fresh` 只提供 correctness、日志抓回和 adapter 比较。
- Schema：只接受当前版本；不支持版本统一返回 `contract_error`。
- 产物策略：build、deployment、run directory、collection 和 summary 均拒绝覆盖现有准确路径。

架构、调用图和证据层级见 [Harness 当前架构](harness-architecture.zh.md)。变量、函数、schema 和主要字段见
[Harness 合同与字段参考](harness-contract-reference.zh.md)。两个应用各运行了什么、correctness 与
benchmark 的区别见[测试程序说明](test-programs.zh.md)。

## 当前 Correctness

三组输入都已通过 QEMU 和板卡 correctness：

| 应用/mode | QEMU | 板卡 correctness | comparator |
| --- | ---: | ---: | ---: |
| GroundCluster synthetic-smoke | 5/5 | 5/5 | 5/5 |
| ScanOdometry provided | 3/3 | 3/3 | 3/3 |
| ScanOdometry pcl_icp | 3/3 | 3/3 | 3/3 |

每组的板卡运行都实际执行了 baseline 与 RVV 两侧，逐帧 `execution_pass`、`parse_pass`、
`correctness_pass` 全为真且没有失败 gate。三组均复用现有 baseline/RVV PCL install，没有重建 PCL。
板卡报告位于 `test-rvv/e2e/log/board/<app>/<collection>/<collection>-correctness/`。

这些结果支持当前 synthetic-data correctness、日志和路径合同。查看任意 collection 的逐帧
`[PASS]`/`[FAIL]`，执行 `make -C test-rvv/e2e board_result APP_ID=<app_id> BOARD_COLLECTION_ID=<collection-id>`。

## 当前有界板卡测量

对三组已通过正确性的部署各做了一轮 `board_benchmark`：每侧预热 3 次、每帧交替运行 10 对。
GroundCluster 完整应用各帧中位数比值为 1.001–1.013x；ScanOdometry `provided` 为 0.965–1.032x，
`pcl_icp` 为 1.003–1.037x。**三组的每帧配对方向都混合（MIXED），没有稳定的完整应用加速结论。**

Scan 的局部配准计时显示更明显的差异（`provided` 约 1.29–1.34x，`pcl_icp` 约 1.08–1.09x），
但那是组件视图，不是完整应用收益，两个 mode 之间也不可互比。命令、计时边界和解释见
[板卡测量与证据边界](benchmark.zh.md)。

## 应用证据入口

两个应用的当前范围、correctness 证据、生产边界和剩余风险只在各自的 evaluation 中维护：

- [GroundCluster evaluation（中文）](../apps/lidar_ground_cluster/doc/lidar_ground_cluster-evaluation.zh.md)
- [GroundCluster evaluation (English)](../apps/lidar_ground_cluster/doc/lidar_ground_cluster-evaluation.en.md)
- [ScanOdometry evaluation（中文）](../apps/scan_odometry/doc/scan_odometry-evaluation.zh.md)
- [ScanOdometry evaluation (English)](../apps/scan_odometry/doc/scan_odometry-evaluation.en.md)

本页不复制其中的数值、run label 或 decision bucket，避免 evaluation 更新后出现两个互相漂移的“当前结果”。

## 证据解释边界

- Python/C++ 测试通过不等于板卡性能成立。
- QEMU 时间不进入性能结论；板卡测量只描述指定合成输入的一轮配对差异。
- 小型合成输入（数百点或 20 点）的计时不能外推到真实点云、其它规模或其它硬件。
- GroundCluster 结论不能外推到 `scan_odometry`，反之亦然。

## 默认下一步

从 [README 中文入口](../README.zh.md) 的快速开始执行。当前 synthetic correctness 已完成；
不要把这些结果解释为性能结论。真实 SemanticKITTI 属于未来工作，需要先完成合法的数据准备和独立校验。
