# 测试入口

## 主机验证

```bash
make -C test-rvv/e2e --no-print-directory test_python
python3 -m unittest discover -s test-rvv/e2e/apps/scan_odometry/tests/python -p 'test_*.py'
make -C test-rvv/e2e --no-print-directory test_cpp APP_ID=lidar_ground_cluster
```

共享 Python suite 覆盖应用 descriptor/adapter、配置解析、部署准备与执行、JSONL 解析、业务 comparator、
超时/退出传播、日志抓回和不覆盖合同。ScanOdometry app-local Python 测试由上面的命令直接运行。
`test_cpp` 目前只编译和运行 GroundCluster C++ 合同；ScanOdometry 的三个 C++ 测试源文件尚未接入公共
Make target，ScanOdometry 的应用级 C++ correctness 由 `qemu_smoke` 覆盖。所有这些测试都不认证构建身份或性能。

测试程序本身做了什么、它们与被测应用的区别见[测试程序说明](test-programs.zh.md)。

## QEMU Correctness

```bash
make -C test-rvv/e2e --no-print-directory qemu_smoke APP_ID=lidar_ground_cluster \
  APP_BUILD_ROOT=<new-ground-build-root>
make -C test-rvv/e2e --no-print-directory qemu_smoke APP_ID=scan_odometry \
  EXPERIMENT=apps/scan_odometry/config/experiments/provided-standard.yaml \
  APP_BUILD_ROOT=<new-scan-provided-build-root>
make -C test-rvv/e2e --no-print-directory qemu_smoke APP_ID=scan_odometry \
  EXPERIMENT=apps/scan_odometry/config/experiments/pcl-icp-standard.yaml \
  APP_BUILD_ROOT=<new-scan-icp-build-root>
```

三次调用各自使用未存在的绝对应用构建根，并复用已有 baseline/RVV PCL install；不构建 PCL。QEMU 只验证本轮
binary 执行、应用输出读取和 comparator correctness，不作性能测量。

GroundCluster 走全部 5 帧；ScanOdometry 的 experiment 声明了 `evidence.qemu_cases`，
所以每个 mode 只跑 `correct`、`dropout`、`planar-non-collinear` 三类 case 的帧对，共 3 个。

## 板卡 Correctness

`board_run_fresh` 使用新 `APP_BUILD_ROOT` 和 `BOARD_COLLECTION_ID`，部署本轮 binary，运行 quick runner，抓回日志并
生成主机 `correctness-report.jsonl`。`board_run` 只接受调用者明确指定的已有远端部署与对应本地 deployment 根目录。
当前三个合成输入的板卡正确性 collection 已完成；新的 collection 仍须使用独占 ID。

板卡 correctness 与 `board_benchmark` 运行的是同一批二进制和同一组参数，区别只在执行次数、
交替顺序和事后统计。`board_benchmark` 是独立的一轮目标板配对测量，不重新发布任何既有日志或 summary。
