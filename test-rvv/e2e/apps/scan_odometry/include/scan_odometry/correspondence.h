// provided 对应关系的应用侧校验和 PCL 容器转换。

#ifndef SCAN_ODOMETRY_CORRESPONDENCE_H
#define SCAN_ODOMETRY_CORRESPONDENCE_H

#include "scan_odometry/types.h"

#include <pcl/correspondence.h>

#include <string>
#include <vector>

namespace scan_odometry {

struct CorrespondenceBuildResult {
  ResultStatus status = ResultStatus::InvalidInput;
  std::string error_code = "invalid_input";
  pcl::Correspondences correspondences;
};

CorrespondenceBuildResult buildProvidedCorrespondences(
    const Cloud& source,
    const Cloud& target,
    const std::vector<CorrespondenceRow>& rows,
    const ProvidedOptions& options);

CorrespondenceBuildResult validateSearchCorrespondences(
    const Cloud& source_current,
    const Cloud& target,
    const pcl::Correspondences& correspondences,
    std::size_t min_correspondences,
    double max_correspondence_distance_m);

}  // namespace scan_odometry

#endif  // SCAN_ODOMETRY_CORRESPONDENCE_H
