# GroundCluster（地面分割与障碍物聚类）

应用源码、配置、fixture（夹具）、测试和 evaluation 均位于本目录。共享 harness 通过
`apps/lidar_ground_cluster/app.yaml` 描述符解析应用，并从
`apps/lidar_ground_cluster/runtime_adapter.py` 加载运行时适配器。

当前三组证据均已完成：

| 证据 | 范围 | 结果 |
| --- | --- | --- |
| QEMU correctness | 合成 smoke 5 帧 | baseline/RVV comparator 5/5 通过 |
| 板卡 correctness | 同一 5 帧，新部署 | 执行、解析、业务比较全部通过 |
| 板卡配对测量 | 同一部署，每帧 10 对 | 完整应用中位数比值 1.001–1.013x，全部 MIXED |

三组都复用了既有 baseline/RVV PCL install，没有重建 PCL。完整应用结果接近 1x 且每帧方向混合，
因此没有稳定的端到端加速结论；详见 evaluation。

QEMU summary、板卡报告和 benchmark 报告都是被 git 忽略的本地运行产物
（`log/board/<app_id>/<collection-id>/`、`log/board/<app_id>/<benchmark-id>/`），
按运行自行生成、不随发布树分发，因此这里不按路径引用。终端命令见
[共享 README](../../README.zh.md#查看显式-rvv-的板卡测量)。

- [应用级 RVV 证据与复现实验报告（中文）](doc/lidar_ground_cluster-evaluation.zh.md)
- [Application-Level RVV Evidence and Reproduction Report (English)](doc/lidar_ground_cluster-evaluation.en.md)
- [共享 README 与板卡 correctness 入口](../../README.zh.md)
- [测试程序说明](../../doc/test-programs.zh.md)
- [数据源说明](../../doc/data-sources.zh.md)
