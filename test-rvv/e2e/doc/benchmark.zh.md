# 板卡测量与证据边界

`qemu_smoke`、`board_run` 和 `board_run_fresh` 只证明正确性。要观察 PCL 显式 RVV 构建开关的
增量，先让指定部署通过板卡正确性，再运行 `board_benchmark`。它复用原部署、二进制和输入，
不重新构建 PCL：

```bash
make -C test-rvv/e2e --no-print-directory board_benchmark \
  APP_ID=<app_id> BOARD_DEPLOYMENT_ID=<passed-correctness-deployment-id>
```

ScanOdometry 的 `provided` 和 `pcl_icp` 也使用各自通过 correctness 的 deployment ID。完整运行顺序见
[E2E 运行指南](runbook.zh.md)。命令默认固定预热 3 次、每帧交替运行
10 对，CPU 与现有 board 配置相同。只采一次，不自动复跑。终端显示每帧的
`full_e2e_ms` 中位数、baseline/RVV 比值和十对的范围。`report.txt` 由 `scripts/board_benchmark.py`
的 `analyze()` 从抓回的 `run-status.tsv` 与逐次 `stdout.jsonl` 生成，再写到该目录；终端打印的
就是这份文件的原文（不是另一份渲染）。报告默认英文，`BOARD_REPORT_LANG=zh` 生成中文版。
`report.txt`、`summary.json`、原始 JSONL 和
stderr 留在新的 `log/board/<app_id>/<benchmark-id>/`。

两侧都使用 `rv64gcv_zvl256b`、Eigen RVV 与编译器自动向量化；RVV 侧的 PCL 库及应用编译额外定义
`__RVV10__`。因此这不是“纯标量 vs RVV”，而是当前完整应用边界中显式 RVV 构建开关的增量。
`provided` 的 SVD 是应用编译的模板路径，`pcl_icp` 还包含搜索；局部计时不能单独证明某个 helper 被命中。
correctness 与 benchmark 的运行方式差异见[测试程序说明](test-programs.zh.md#4-correctness-与-benchmark-的区别)。

## 当前合成输入上的测量

| 应用 | 完整应用比值范围 | 解释 |
| --- | --- | --- |
| GroundCluster | 各帧中位数 1.001–1.013x | 5/5 帧配对方向混合，未见稳定完整应用收益 |
| ScanOdometry `provided` | 各帧中位数 0.965–1.032x | 完整应用配对方向混合；配准组件约 1.29–1.34x |
| ScanOdometry `pcl_icp` | 各帧中位数 1.003–1.037x | 完整应用配对方向混合；配准组件约 1.08–1.09x |

每帧只有 10 对，一轮 collection，输入是仓库内的小型合成 fixture。表中组件差异来自应用自己的
`registration_total_ms`/`pcl_call_ms`，不是整个应用加速比；不能把它们与 `full_e2e_ms` 相加。
两个 Scan mode 的组件也不可互比：`provided` 量的是应用侧模板 SVD，`pcl_icp` 量的是 PCL 动态库搜索，
它们不是同一个实验的两次重复。

GroundCluster 的 `compute_only_ms` 各帧中位数比值为 0.997–1.026x，与完整应用一样方向混合。

**边界。** 一轮测量、小型合成输入、单一硬件。当前不授予跨数据规模、真实点云或其它硬件的
稳定性能结论，也不支持“RVV 更快”或“RVV 无效”任一方向的结论。复跑预算为 0，决策桶为
`descriptive_only`。

上表数值来自各次运行自己的 `log/board/<app_id>/<benchmark-id>/report.txt`。该目录被 git 忽略，
属于本地运行产物，不随发布树分发，因此本文只记录结论与比值，不按具体路径链接这些报告。
