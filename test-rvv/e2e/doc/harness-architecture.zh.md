# E2E Harness 架构

## 当前职责

harness（测试框架）提供应用配置、实际应用编译、correctness 单侧执行、QEMU/板卡正确性、严格 JSONL 解析、
逐帧配对、adapter comparator、失败传播、日志抓回，以及复用已通过正确性部署的一轮板卡配对测量。
正式性能采集、重复采集、证据体检、反汇编与消融构建不属于当前接口。

## 入口调用图

    qemu_smoke
      -> prepare_synthetic_smoke
      -> build_baseline + build_rvv
      -> build_profile.py qemu-smoke
      -> app adapter parser/comparator

    board_run
      -> preflight exact existing deployment
      -> run_board_quick
      -> fetch_board_logs
      -> runner.correctness board-collection

    board_run_fresh
      -> build_baseline + build_rvv
      -> prepare_board_deploy + deploy_board
      -> run_board_quick
      -> fetch_board_logs
      -> runner.correctness board-collection

    board_benchmark
      -> preflight exact existing deployment
      -> 校验该部署的 correctness-report.jsonl 全部通过
      -> run_board_benchmark.sh（预热 + 交替配对）
      -> scripts/board_benchmark.py 统计并写出 report.txt/summary.json

## 保留组件

| 组件 | 作用 |
| --- | --- |
| runner.execute.run_case | correctness 单侧逐帧执行、超时和运行记录 |
| runner.correctness | 原始 JSONL 解析、逐帧身份关联和 adapter comparator |
| scripts/build_layers.py | 从显式 PCL install 编译新应用 binary，并检查真实动态依赖 |
| scripts/generate_evidence_manifest.py | 最小部署准备与抓回目录的拒绝覆盖发布 |
| scripts/run_board_quick.sh | 统一的板卡正确性执行器 |
| scripts/run_board_benchmark.sh | 板卡上的预热与交替配对测量执行器 |
| scripts/board_benchmark.py | 复用已通过正确性的部署，统计并写出配对测量报告 |
| scripts/qemu_evidence.py | QEMU 正确性摘要和逐帧输出 |

## 板卡报告

quick runner 只生成 run-status.tsv 与每侧 stdout/stderr。主机 comparator 按部署 order.tsv、
每帧 NUL 分隔参数和状态表建立 side/run_id 对应，加载 app_id 对应的 runtime adapter，
逐帧解析输出并调用应用业务比较器。correctness-report.jsonl 保存在本地本次 correctness collection，
执行、解析、比较任一失败都会使 board_run 或 board_run_fresh 非零退出。部署从明确的本轮 binary
解析并复制运行库、SONAME 别名和 loader。

## 证据边界

QEMU 与板卡 correctness 结果只支持正确性、日志合同和执行路径命中。性能、repeated、证据体检和
反汇编入口不属于当前接口。`board_benchmark` 提供一轮目标板配对测量，其边界见
[板卡测量与证据边界](benchmark.zh.md)。
