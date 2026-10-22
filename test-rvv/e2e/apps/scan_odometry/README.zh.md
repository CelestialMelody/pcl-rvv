# ScanOdometry（点云配准与轨迹估计）

ScanOdometry 是一个应用级点云配准程序，正式 mode（模式）为 `provided` 与 `pcl_icp`。`provided` 从
source/target PCD 和 correspondence TSV（对应关系表）读取配对；`pcl_icp` 使用 PCL 的对应关系搜索并
迭代到收敛。当前输入为仓库内确定性 synthetic fixture，范围固定为 `pcl::PointXYZ`、`float`、
dense xyz AoS。

共享 runner 以 `app_id=scan_odometry` 发现应用，读取
`apps/scan_odometry/app.yaml` 描述符，并从 `apps/scan_odometry/runtime_adapter.py` 加载运行时适配器。
应用 parser 从各自配置路径读取 runtime 和 schema 文件。

输入 source SHA、PCD/TSV 路径、C++ 对真实输入的 SHA 与 canonical pair identity 检查、严格 JSONL parser、
两侧帧配对和业务 comparator 保留。应用输出保留配准业务字段、正确性结果及计时；结果 fingerprint/checksum
已删除，正式性能采集入口不属于当前接口。QEMU/单次板卡正确性入口只提供 correctness；另有独立的有界
板卡配对测量命令。

## 当前证据

| 证据 | `provided` | `pcl_icp` |
| --- | --- | --- |
| QEMU correctness | 3/3 通过 | 3/3 通过 |
| 板卡 correctness | 3/3 通过 | 3/3 通过 |
| 板卡配对测量（完整应用中位数比值） | 0.965–1.032x，全部 MIXED | 1.003–1.037x，全部 MIXED |

两个 mode 各只跑 3 个帧对，因为 experiment 声明了
`evidence.qemu_cases: [correct, dropout, planar-non-collinear]`。配准组件比值在两个 mode 上都大于 1
（`provided` 约 1.29–1.34x，`pcl_icp` 约 1.08–1.09x），但组件视图不等于完整应用收益，两个 mode 也不可互比。

## 两个 mode 的区别

| | `provided` | `pcl_icp` |
| --- | --- | --- |
| 对应关系来源 | 外部提供的 TSV | PCL `CorrespondenceEstimation` 搜索 |
| 是否迭代 | 否，一次 SVD 求解 | 是，最多 30 轮，带收敛判据 |
| 主要成本落点 | `rigid_svd_ms`（应用模板实例化） | `correspondence_build_ms`（PCL 动态库搜索） |

两者共用输入门禁、协方差秩退化检查、SVD 刚体求解和残差校验。它们不是同一个实验的两次重复，
所以结果不一致是预期的，原因见 evaluation 第 3 节。

本地 app-local 测试入口：

```bash
python3 -m unittest discover \
  -s test-rvv/e2e/apps/scan_odometry/tests/python -p 'test_*.py'
```

其他资料：

- [应用级 RVV 证据与复现实验报告（中文）](doc/scan_odometry-evaluation.zh.md)
- [Application-Level RVV Evidence and Reproduction Report (English)](doc/scan_odometry-evaluation.en.md)
- [数据集配置](config/datasets/README.zh.md)
- [实验配置](config/experiments/README.zh.md)
- [测试程序说明](../../doc/test-programs.zh.md)
- [数据源说明](../../doc/data-sources.zh.md)
- [共享 harness README](../../README.zh.md)
