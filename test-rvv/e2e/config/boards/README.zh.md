# 板卡配置

本目录保存目标硬件、采集环境和统计合同。目前提供 `milkv-jupiter.yaml`，固定 VLEN
（向量寄存器位宽）、预热次数、配对次数、顺序 seed、自助法重采样参数和性能决策阈值。

当前 board correctness 命令只消费 `BOARD_CPU_LIST` 和固定超时；上面这些性能相关字段不进入
correctness 链路。实际运行 `board_benchmark` 时的预热与配对次数由
`BOARD_BENCHMARK_WARMUPS`、`BOARD_BENCHMARK_PAIRS` 控制（默认 3 / 10，上限 20 / 50），
因此这里的统计参数是配置合同，不是当前测量命令的取值来源。

配置文件只声明连接环境变量名。实际用户名、主机地址和远端部署基路径分别通过
`PCL_RVV_BOARD_USER`、`PCL_RVV_BOARD_HOST` 和 `PCL_RVV_BOARD_REMOTE_PATH` 提供，
不得写入公共 YAML、文档或日志摘要。字段定义见
[配置说明](../../doc/configuration.zh.md#板卡配置)。

板卡 target 不提供默认应用，必须显式传入 `APP_ID=<registered-app-id>`。

`PCL_RVV_BOARD_REMOTE_PATH` 不表示已有部署的准确目录。首次部署入口会在其下派生
`<app-id>/<collection-id>`；运行已有部署时应单独传入
`BOARD_EXISTING_DEPLOYMENT_PATH=<exact-existing-deployment-path>`。
