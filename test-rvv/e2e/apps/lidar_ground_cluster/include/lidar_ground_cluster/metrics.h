#pragma once

#include "lidar_ground_cluster/types.h"

namespace lidar_ground_cluster {

// 质量计算只沿用权威 source_point_id 和 voxel provenance，不做坐标近邻匹配。
QualityReport evaluateTruth(const FrameResult& result, const FrameInput& input);

}  // namespace lidar_ground_cluster
