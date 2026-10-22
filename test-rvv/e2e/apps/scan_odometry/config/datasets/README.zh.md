# scan_odometry 数据集配置

本目录保存该应用的 dataset 配置。第一版只使用应用内置的确定性合成数据，不引入 SemanticKITTI
或其它真实数据。正式入口为 `synthetic-standard.yaml`，数据根由
`PCL_RVV_SCAN_ODOMETRY_DATA_ROOT` 提供，仓库内对应 fixture 位于
`data/fixtures/synthetic-standard/`。

字段结构以 [`dataset.schema.yaml`](../schema/dataset.schema.yaml) 为准，字段消费者和影响范围登记在
[`field-consumers.yaml`](../field-consumers.yaml)。帧对清单绑定
source/target/TSV 原始字节 SHA-256，dataset 与 experiment 的算法字段属于应用专属 schema，
不复用 GroundCluster 的 ROI、VoxelGrid、SAC 或 clustering 结构。
