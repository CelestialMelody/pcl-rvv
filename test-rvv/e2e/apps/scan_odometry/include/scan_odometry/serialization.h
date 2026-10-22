// ScanOdometry 机器 JSONL 输出合同（Phase 4 冻结）。
//
// 设计要点：
//   - 一行记录同时绑定 frame identity、pipeline 结果、可选真值误差和两种计时视图；
//   - `io_ms` 与 `full_e2e_ms` 是两个视图共享的公共区间，提升到顶层只写一次，避免重复计时；
//   - `stage_ms` 只放互斥 stage，`attribution_ms` 只放 PCL/app 归因二分，两者严禁相加；
//   - 非 `estimated` 结果的两个 MSE 字段输出 null，避免与“零残差完美拟合”混淆；
//   - 本函数不含 `serialization_ms` 与 `outer_wall_clock_ms`；完整进程成本由正式 board
//     execution record 提供，应用不得自报。

#ifndef SCAN_ODOMETRY_SERIALIZATION_H
#define SCAN_ODOMETRY_SERIALIZATION_H

#include "scan_odometry/types.h"

#include <string>

namespace scan_odometry {

// 把 pipeline 组件计时聚合为冻结的互斥 stage 视图。
//
// 归属固定：`covariance_rank_ms` 计入 `validate_prepare_ms`；
// `residual_calculation_ms + convergence_check_ms` 计入 `residual_quality_ms`；
// `orchestration_ms` 作为余项使 stage 之和闭合到 `full_e2e_ms`。
StageTiming aggregateStageTiming(const PipelineTiming& timing);

// 把 pipeline 组件计时聚合为 PCL/app 归因视图。
//
// `app_bookkeeping_ms` 作为余项使归因之和闭合到 `full_e2e_ms`；该视图与 `StageTiming`
// 描述同一段时间，消费方严禁相加。
AttributionTiming aggregateAttributionTiming(const PipelineTiming& timing);

// Phase 4 的正式单行 JSONL 记录（不含行尾换行）。这是应用唯一的机器输出入口：Phase 2 的
// 最小 `serializeResultJson` 已被本合同的完整字段集合取代并删除，不再保留兼容包装。
//
// 记录不合法（非有限或负计时、estimated 状态缺少有效位姿、失败状态却带有效位姿）时抛出
// `std::invalid_argument`，不静默写出可疑数据。
std::string serializeOutputJsonl(const OutputRecord& record);

}  // namespace scan_odometry

#endif  // SCAN_ODOMETRY_SERIALIZATION_H
