# 诊断入口与 Row Source Policy

本文定义 production-shaped diagnostic（生产形态诊断）、staged candidate（分阶段候选）和
production direct（真实生产路径证据）的边界。

## 分层规则

- staged candidate：可以只覆盖标量路径中的一个阶段，例如公式、load/gather、staging（分阶段暂存）或 reduction（规约）。它不能替代完整入口证据。
- production-shaped diagnostic：用 test-only 代码模拟真实公开入口、对象状态和数据流。它用于判断是否值得接 production，但仍不是 production direct。
- production direct：真实 production 源码中的公开入口命中 RVV dispatch（分流逻辑）后的证据。只有它能证明生产分流成立。

public-entry-shaped（公开入口形态相似）不等于 production dispatch。测试专用 wrapper 即使参数和公开入口相同，也不能证明真实源码已经接入 RVV。

diagnostic evidence（诊断证据）不等于 production evidence（生产证据）。诊断中的板卡 speedup 只能支持候选判断，不能直接写成 production-ready。

## Row Source Policy

ordered-cloud-pair（顺序点云对，source/target 按相同下标一一对应）、source-indexed-cloud-pair
（源索引点云对）、dual-indexed-cloud-pair（双索引点云对）和 correspondence-pair
（对应关系点对）是不同 row source policy（行来源策略）。production 必须逐 policy 独立批准。

- ordered-cloud-pair：source 和 target 按同一下标一一对应。
- source-indexed-cloud-pair：source 由 indices 指定，target 可能顺序扫描或另有策略。
- dual-indexed-cloud-pair：source 和 target 分别由两个索引数组指定。
- correspondence-pair：点对由 correspondence 结构中的 query/match 索引指定。

RowSourcePolicy 只负责 row source。shared math pipeline（共享数学流水线）负责 finite mask（有限值掩码）、公式、staging/reduction、`accepted_points` 和 `ATA/ATb` 等后段。

设计时不要把 row source 和 math pipeline 混在一个不可审查 helper 中。推荐文档显式写：

```text
row source -> field load/gather -> finite mask -> formula -> staging/reduction -> accepted_points -> ATA/ATb
```

这里的 row source policy（行来源策略）更准确地说是 row-source ingress policy（行来源入口策略）。它只描述每一行从哪里来、如何展开成 source/target/weight 三元组，以及这些展开是否计入 bench；它不等于整条 RVV 优化 family（优化族）或完整的生产策略。ordered-cloud-pair、source-indexed-cloud-pair、dual-indexed-cloud-pair 和 correspondence-pair 可以共享同一段 math kernel（数学内核）或 reduction/formula family，但每个 policy 都需要单独的 entry adapter（入口适配器）和证据边界。

如果已有某个 policy 采纳了更强的 math family，其他 policy 不能默认继承“同一 family 也一定适用”。必须按 policy 逐一补 candidate、bench、board 和 production direct 证据，或者写出为什么 dataflow / gather / spill / staging 成本让 family 不适用。

## Test Support 结构边界

当配置解析出的测试资产中的 helper header（辅助头文件）混合了可以独立变化、拥有不同输入输出或副作用、需要不同
调用者，或无法通过稳定接口分别理解的标量 reference、RVV math、row source policy、reduction candidate、component
ablation 和 bench/test wrapper 时，应考虑拆成稳定聚合头和内部头文件。文件长度本身只作为审查上下文：

- 短 prompt 恢复 phase loop 时，即使用户没有显式要求“重构测试框架”，也要把 RVV test support architecture（RVV 测试支撑架构）作为完成度审计项。若当前 topic 的测试入口、helper、bench case、文档或 evidence boundary 已经难以区分 reference / diagnostic / production direct 职责，应把拆分或重构列为当前 phase 的候选未完成项。
- 不要把某个 sibling topic（同类主题）的文件清单、缩写、目录结构或实现族机械复制过来；只继承通用职责划分和质量 bar。具体拆分应从当前 topic 的源码、测试、bench、证据和 dirty isolation 推导。
- 先做 test support shape scan（测试支撑形态扫描），再决定具体迁移动作。可迁移对象包括根目录长
  `test_*.cpp` / `bench_*.cpp`、单个大聚合头、多职责 helper header、旧 `test_support/` 目录、
  已有 `include/` / `include/impl/`、script、bench case registry 或其它等价支撑代码。不要把
  `test_support/` 当作必然存在的目录；只有当前 topic 真的有旧 `test_support/` 目录时，才把
  “移出 `test_support/`”写成具体动作。

shape scan 的最小输出表：

```text
| shape | present | paths | roles found | risk if unchanged | decision | next action |
```

`shape` 至少覆盖 root test source、root bench source、`src/` source、aggregator header、single large
helper header、legacy `test_support/` directory、`include/impl` internal helpers、topic-local script、
bench case registry、Makefile / board target、topic-local docs、`doc-rvv` long-term doc 和 evidence registry。
没有某种形态时写 `not_present`；存在但暂不迁移时写清它属于 `phase_deferred + unblocked` 还是
`turn_stop_deferred`。如果当前 topic 已有旧 `test_support/`，默认动作是按 `test_support.internal_directory`
解析出的内部目录迁移或拆分；只有外部依赖、用户兼容要求、dirty isolation 风险或同轮无法更新引用时才临时保留。

- 默认偏好来自 `.agents/config/defaults.yaml` 的 `test_support` 配置：按
  `helper_split_primary_axis: responsibility` 做 responsibility-first（职责优先）审查。每个模块或文件应围绕
  一个主要职责组织；是否需要拆分，取决于职责是否可以独立变化、输入输出或副作用是否不同、调用者能否通过稳定
  接口理解行为，以及边界是否能独立测试和维护。行数、函数数量和职责数量只能作为审查上下文，不能自动触发
  finding（问题）、拆分、延期或失败。
- 测试支撑中的职责边界应按行为判断：reference（参考实现）负责定义可比较的语义，fixture（夹具）负责构造输入和
  初始状态，adapter（适配器）负责把应用或生产入口接到测试合同，assertion（断言）负责检查可观察结果，bench
  （性能测试）负责 workload、计时和输出合同。若两个职责共享输入输出、错误处理和副作用，并由同一调用者以一个
  稳定接口理解，可以保留在同一模块；若它们独立变化、拥有不同错误或副作用边界、需要不同调用者，或混合后无法
  单独验证，则应拆分到内部目录，并记录接口和迁移影响。
- 外部 include 入口保持当前 topic 的稳定命名。每个 topic 必须先确定一个稳定的 topic token（主题短标识）。
  短 topic 默认直接使用完整 topic 名；只有完整 topic 名过长、会让 `src` / `include` 文件名明显难读时，
  才使用清晰、唯一、可追溯的 abbreviation（缩写）。使用缩写时，应在 README 或 handoff 中说明
  `<topic> -> <topic-token>` 的映射。
- 新 topic 默认放在 `test_support.aggregator_directory` 解析出的目录下，并按
  `test_support.aggregator_prefix`、topic token 和 `test_support.aggregator_extension`
  生成宽口径 aggregator header（聚合头文件）。当前默认 `test_support.aggregator_prefix` 可为空，
  此时宽口径入口形如 `<topic-token>.h`；长名 topic 可以使用稳定缩写，短 topic 可直接是
  `<topic>.h`。本文不固定任何 topic token、目录字面量或完整文件名。
- role-specific aggregator（按入口角色拆出的聚合头）优先和 `src` 入口同向命名。默认
  `test_support.role_aggregator_name_order: role_topic` 表示使用 `<role>_<topic-token>.h`，
  例如 `test_<topic-token>.h` 和 `bench_<topic-token>.h`，分别对应按
  `artifact_layout.test_source_template` 和 `artifact_layout.bench_source_template` 解析出的源码。若 topic 使用旧命名或本机 override，应在 README / handoff 中说明。
- `.agents/local/user-preferences.yaml` 可覆盖本机命名偏好，例如聚合入口目录、聚合入口前缀、
  role-specific aggregator 命名顺序、topic token / abbreviation 策略、内部目录、扩展名和内部头文件是否带
  topic token 前缀。不要默认创建或提交本机 override（覆盖）文件；若使用本机覆盖，Handoff Packet
  只说明读取了哪些覆盖项和最终生效行为。
- 历史 topic 若已有旧聚合入口或旧路径 wrapper，默认应更新引用并删除旧入口。只有存在明确外部依赖、
  用户限定必须兼容、或同轮修改会误伤 dirty isolation 时，才可临时保留 compatibility alias（兼容别名）。
  若继续保留兼容别名，Handoff Packet 必须说明具体依赖、为什么不能同轮删除、删除条件和默认下一阶段。
- 只有内容确实是狭义 diagnostic/probing（诊断 / 探针）时，才使用配置或当前 topic 既有结构指定的狭义诊断位置。
- 内部实现优先放到 `test_support.internal_directory` 解析出的目录。`test_support.internal_header_roles`
  是通用职责词表，不是每个 topic 必须照抄的文件清单。默认角色应保持跨模块通用，例如
  `core_types`、`fixtures`、`references`、`adapters`、`candidates`、`assertions`、
  `bench_harness` 和 `bench_cases`；topic 可按领域再细分，但不要把某个 topic 的算法形状写回
  defaults（默认配置）。
  是否使用 topic token 前缀由 `test_support.prefer_topic_token_prefixed_internal_headers` 决定。例如该配置为
  true 时，内部头文件名应由 topic token、职责名和 `test_support.internal_header_extension` 组合生成。
- 领域细分应从通用职责派生：registration topic 可以在 `fixtures` / `adapters` / `candidates`
  下继续拆出 row source policy（行来源策略）、reduction（规约）或 formula candidate（公式候选）；
  math topic 可以拆 special values（特殊值）或 kernels（内核）；filter topic 可以拆 neighborhood
 （邻域）和 boundary cases（边界样本）。这些是局部命名，不是全局默认角色。
- topic 的 test / bench 源码默认按 `artifact_layout.test_source_template` 和
  `artifact_layout.bench_source_template` 解析；默认模板使用 `{topic_token}`，不是强制使用完整 `{topic}`。
  topic Makefile 或等价 harness 应引用解析后的源码路径，
  并把 `test_support.aggregator_directory` 解析出的目录加入 include path，使 test / bench 只 include
  聚合入口，不直接依赖内部实现目录。
- `src/test_*.cpp` 和 `src/bench_*.cpp` 本身也要保持可理解的入口职责。是否拆成多个 `.cpp`，由 case 意图、输入输出、
  错误处理、外部副作用和调用者可理解性决定；需要拆分时按 evidence layer（证据层）和入口职责拆分，并更新 topic
  Makefile 的 `SRCS_TEST` / `SRCS_BENCH`。文件行数、函数数量或职责标签数量本身不能触发拆分或验收失败。
  拆分后 test 源码应主要呈现 TEST 清单；bench 源码应主要呈现 `main`、CLI 入口和输出合同。
- 如果 bench case registry（用例注册表）已经成为主要长度来源，优先把具体 case 组装逻辑拆到
  `bench_cases` 角色的内部头或源文件，保持外层 bench 源码薄入口。case 名、case-filter、计时边界、
  checksum 和 trace 输出格式属于证据合同，结构拆分时必须保持不变；若确实改动，应单独说明并重跑
  bench 解析脚本。
- 如果内部实现确实只包含狭义 diagnostic/probing helper，也可以使用狭义诊断位置；一旦混入 bench-facing wrapper 或 component ablation，优先使用宽口径 test support 位置。
- 每个内部头文件开头写中文说明：本文件负责什么，属于 RVV 测试证据支撑，不能证明 production dispatch。
- 拆分应先保持算法逻辑、case 名、bench 逻辑和证据口径不变；若同时重写算法或 bench，应作为单独变更说明并重跑对应验证。
- header-only test support 拆分后，验证时不要只依赖已有二进制或直接 `make build/...`。如果 topic
  harness 只把 `.cpp` 写进 `SRCS_TEST` / `SRCS_BENCH`，应先使用对应 `clean_test_*`、`clean_bench_*`
  或会主动清理的 compare/run target，确保 std/RVV 两边都重新编译。
- 文档和 handoff 要说明 aggregator 入口仍稳定，避免 reviewer 误以为 public test/bench include 合同改变。

## 退化归因边界

correspondences 或 indexed 路径退化不能单因归因为 gather（离散加载）。可能原因还包括：

- query/match 展开。
- 容器访问和 bounds check（边界检查）。
- baseline 标量路径本身更短。
- 索引分布局部性差。
- weight 或 field offset 额外加载。
- `vcompress`、buffer 写回或 scalar tail。
- Eigen solver 或后段成本稀释。

没有 component ablation（组件消融）或 profile（性能剖析）时，归因必须写成假设。
