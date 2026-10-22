// ScanOdometry provided 模式的正式 app-local pipeline 入口。

#ifndef SCAN_ODOMETRY_PIPELINE_H
#define SCAN_ODOMETRY_PIPELINE_H

#include "scan_odometry/types.h"

#include <string>
#include <optional>
#include <vector>

namespace scan_odometry {

Mode parseMode(const std::string& value);

PipelineResult runProvided(const Cloud& source,
                           const Cloud& target,
                           const std::vector<CorrespondenceRow>& rows,
                           const ProvidedOptions& options);

// 自有 ICP 收敛判定。
//
// `current_mean_squared_residual_m2` 必须是当前轮**应用 T_delta 之后**的残差，而不是本轮搜索
// 返回的距离；搜索前 MSE 只作为诊断字段，不参与收敛门禁。`previous_mean_squared_residual_m2`
// 是上一轮同一口径的残差，第一轮传 `std::nullopt`。
ConvergenceResult evaluateIcpConvergence(
    const Eigen::Matrix4f& delta,
    double current_mean_squared_residual_m2,
    std::optional<double> previous_mean_squared_residual_m2,
    const IcpOptions& options);

PipelineResult runPclIcp(const Cloud& source,
                         const Cloud& target,
                         const IcpOptions& options);

}  // namespace scan_odometry

#endif  // SCAN_ODOMETRY_PIPELINE_H
