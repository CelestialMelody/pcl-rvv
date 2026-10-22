#pragma once

#include "lidar_ground_cluster/adapters.h"

namespace lidar_ground_cluster {

class LidarPipeline {
 public:
  FrameResult run(const FrameInput& input, const PipelineConfig& config,
                  TimingMode timing_mode) const;
};

}  // namespace lidar_ground_cluster
