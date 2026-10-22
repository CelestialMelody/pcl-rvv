# E2E Harness 合同与字段参考

本文记录当前配置、构建、最小部署和正确性比较合同。正式性能采集、重复采集、证据体检和反汇编入口已删除，
不属于当前接口。

## 当前配置和入口

| 配置/入口 | 当前作用 |
| --- | --- |
| config/builds/baseline.yaml、rvv.yaml | baseline 与 RVV 两侧应用构建配置 |
| runner/cli.py | run-one 与 compare 的执行和正确性入口 |
| runner/execute.py | 单侧逐帧运行、失败记录和 stdout/stderr |
| runner/correctness.py | JSONL 读取、身份配对、应用 adapter 比较和板卡 collection 报告 |
| scripts/generate_evidence_manifest.py | 最小部署树准备与抓回目录的拒绝覆盖发布 |
| scripts/build_layers.py | 从显式 PCL install 编译新的应用 binary，并检查真实动态依赖 |
| scripts/run_board_quick.sh | 逐帧执行 baseline/candidate，生成状态表和 stdout/stderr |

## 板卡正确性

board_run_fresh 在新的应用构建目录编译两侧并准备部署，再运行 quick runner、抓回本次输出并调用：

    python3 -m runner.correctness board-collection
      --collection-root <本地 collection>/<collection-id>-correctness
      --deployment-root <本地 deployment>
      --app-id <app-id>

board_run 使用调用者同时提供的准确远端部署路径和对应本地 deployment 根目录。两者均以
correctness-report.jsonl 保存逐帧比较结果；完整成功要求执行、输出解析和业务 comparator
全部通过。运行失败后仍尝试抓回；若抓回成功，比较器会写明失败帧并以非零状态结束。SSH 或抓回
失败保持独立的外部失败状态。

本地报告位于：

    <BOARD_OUTPUT_ROOT>/<BOARD_COLLECTION_ID>/<BOARD_COLLECTION_ID>-correctness/
      run-status.tsv
      runs/<run_id>/stdout.jsonl
      runs/<run_id>/stderr.log
      correctness-report.jsonl

## 最小部署树

部署目录只包含本次运行需要的实体和逐帧输入合同：

    bin/{baseline,candidate}/<binary>
    lib/{baseline,candidate}/<动态库、SONAME 别名和加载器>
    data/<frame manifest 与输入>
    args/<frame_id>.args
    order.tsv
    correctness-thresholds.yaml
    deployment-files.list
    run_board_quick.sh

deployment-files.list 是主机供 rsync 使用的相对路径列表，不含摘要或远端执行认证。动态依赖从明确的
本轮 binary 解析，复制实际库、SONAME 名称和 loader。远端运行目录由 quick runner 新建，抓回发布拒绝
覆盖已有 collection。

输入 source SHA、JSONL 严格解析、五项 adapter ABI 和两个应用的业务 comparator 仍保留。
`CommonFrameEnvelope` schema v2 不含结果 fingerprint/checksum；两应用 JSONL 保留业务输出、输入身份、
正确性字段和计时。应用描述符（`app.yaml` 的 `schema_version: 4`）声明应用资产路径，adapter 固定从
`apps/<app_id>/runtime_adapter.py` 加载，运行合同文件不参与 app identity。构建和 deployment manifest
不属于当前运行合同。

## 证据边界

QEMU 和板卡结果只支持对应应用身份、输入集合和执行路径上的正确性结论。性能、重复采集、证据体检
与反汇编分析不属于当前接口，不形成当前性能结论。
