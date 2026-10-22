# 端到端应用目录

本目录隔离各端到端应用的应用专属资产。共享构建档案、板卡配置、runner 和正确性接口仍由
`test-rvv/e2e` 统一维护，避免每个应用复制一套运行系统。

当前状态：

- `lidar_ground_cluster/` 包含 `app.yaml` 应用描述符、`src/`、`include/`、`tests/`、
  `config/{datasets,experiments}/` 和 `data/fixtures/` 都在本目录下。共享 harness 通过
  `runner/app_registry.py` 解析描述符，不再固定应用名或根级 `src`/`include`。
  `Makefile` 的 `build_*`、`qemu_smoke`、`board*` 等命令名保持不变。
- `scan_odometry/` 注册 `provided` 和 `pcl_icp` 两种应用模式，使用 PointXYZ、float、dense xyz AoS
  和仓库内确定性合成 fixture。两种模式的算法差异、当前正确性范围与配对测量见应用 README 和 evaluation。
- 根级 `config/schema/`（仅共享 build/module set/board/退出状态合同）、`config/builds/`、
  `config/boards/`、`runner/`、`scripts/`、`Makefile`、`board.mk` 和通用 Python 合同测试保持共享地位。

应用稳定 ID 使用小写下划线命名，`app_id` 与 `binary_name` 只允许 `[a-z][a-z0-9_]*`。文档标题
可以使用 `LiDAR` 等正常术语，但脚本路径、配置引用和证据身份不使用大小写混合名称。

## 每个应用的描述符

新增应用时，在本目录下建 `<app_id>/app.yaml`，至少声明 `app_id`、`binary_name`、
`source_dir`、`sources`、`include_dirs`、`app_test_source`、`dataset_config_dir`、
`experiment_config_dir` 和 `fixture_dir`。未知 `app_id`、缺失字段、非法相对路径和路径逃逸
都会失败关闭。共享构建器、runner 和部署准备器使用描述符中的路径和模块要求定位应用资产；配置与输入
由 app-local schema、adapter 和 comparator 校验。

## 导航

- [GroundCluster README](lidar_ground_cluster/README.zh.md)
- [GroundCluster evaluation](lidar_ground_cluster/doc/lidar_ground_cluster-evaluation.zh.md)
- [ScanOdometry README](scan_odometry/README.zh.md)
- [ScanOdometry evaluation](scan_odometry/doc/scan_odometry-evaluation.zh.md)
- [测试程序说明](../doc/test-programs.zh.md)
- [数据源说明](../doc/data-sources.zh.md)
- [共享 harness 架构](../doc/harness-architecture.zh.md)
