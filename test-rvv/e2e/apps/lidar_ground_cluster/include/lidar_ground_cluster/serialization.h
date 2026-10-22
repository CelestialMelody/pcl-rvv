#pragma once

#include <string>

#include "lidar_ground_cluster/types.h"

namespace lidar_ground_cluster {

// 主体不含 serialization_ms/full_e2e_ms；两者只有在计时停止后才封装。
std::string serializeResultBody(const FrameResult& result);
std::string wrapTimedJsonl(const std::string& body, double full_e2e_ms,
                           double serialization_ms = 0.0);
std::string serializeErrorJsonl(ErrorCode code, const std::string& message);

}  // namespace lidar_ground_cluster
