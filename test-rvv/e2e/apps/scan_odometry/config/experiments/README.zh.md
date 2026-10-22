# scan_odometry 实验配置

本目录保存该应用的 experiment 配置。正式模式只有 `provided` 和 `pcl_icp`，分别由
`provided-standard.yaml` 与 `pcl-icp-standard.yaml` 定义；ordered-cloud-pair
仅为开发期参考。第一阶段固定 `pcl::PointXYZ`、`Scalar=float`、dense xyz AoS、有效对应点数 >= 16。

字段结构以 [`experiment.schema.yaml`](../schema/experiment.schema.yaml) 为准，字段消费者和影响范围登记在
[`field-consumers.yaml`](../field-consumers.yaml)。两份 experiment 不能继承对方的算法字段，
也不复用 GroundCluster 的 ROI/SAC/clustering 字段。
