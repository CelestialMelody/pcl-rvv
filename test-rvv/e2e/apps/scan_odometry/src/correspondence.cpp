// 把已经由 Python TSV parser 读取的记录再次按 C++ pipeline 边界失败关闭，并转换成
// PCL Correspondences。重复校验用于防止未来 CLI 或 adapter 绕过 Phase 1 parser。

#include "scan_odometry/correspondence.h"

#include <algorithm>
#include <cmath>
#include <limits>

namespace scan_odometry {

CorrespondenceBuildResult buildProvidedCorrespondences(
    const Cloud& source,
    const Cloud& target,
    const std::vector<CorrespondenceRow>& rows,
    const ProvidedOptions& options)
{
  CorrespondenceBuildResult result;
  if (options.min_correspondences < 16 ||
      !std::isfinite(options.distance_tolerance_m2) ||
      options.distance_tolerance_m2 < 0.0) {
    result.error_code = "invalid_provided_options";
    return result;
  }
  if (rows.size() < options.min_correspondences) {
    result.status = ResultStatus::InsufficientCorrespondences;
    result.error_code = "insufficient_correspondences";
    return result;
  }

  result.correspondences.reserve(rows.size());
  int previous_query = -1;
  for (const CorrespondenceRow& row : rows) {
    if (row.query_index < 0 || row.match_index < 0 ||
        static_cast<std::size_t>(row.query_index) >= source.size() ||
        static_cast<std::size_t>(row.match_index) >= target.size()) {
      result.error_code = "correspondence_index_out_of_range";
      result.correspondences.clear();
      return result;
    }
    if (row.query_index <= previous_query) {
      result.error_code = "duplicate_or_unsorted_query_index";
      result.correspondences.clear();
      return result;
    }
    if (!std::isfinite(row.squared_distance) || row.squared_distance < 0.0) {
      result.error_code = "invalid_squared_distance";
      result.correspondences.clear();
      return result;
    }
    const Eigen::Vector3f delta =
        source[static_cast<std::size_t>(row.query_index)].getVector3fMap() -
        target[static_cast<std::size_t>(row.match_index)].getVector3fMap();
    const double recomputed = static_cast<double>(delta.squaredNorm());
    const double tolerance = std::max(
        options.distance_tolerance_m2, std::abs(row.squared_distance) * 1e-6);
    if (std::abs(recomputed - row.squared_distance) > tolerance) {
      result.error_code = "squared_distance_mismatch";
      result.correspondences.clear();
      return result;
    }
    result.correspondences.emplace_back(row.query_index,
                                        row.match_index,
                                        static_cast<float>(row.squared_distance));
    previous_query = row.query_index;
  }
  result.status = ResultStatus::Estimated;
  result.error_code = "none";
  return result;
}

CorrespondenceBuildResult validateSearchCorrespondences(
    const Cloud& source_current,
    const Cloud& target,
    const pcl::Correspondences& correspondences,
    std::size_t min_correspondences,
    double max_correspondence_distance_m)
{
  CorrespondenceBuildResult result;
  if (min_correspondences < 16 ||
      !std::isfinite(max_correspondence_distance_m) ||
      max_correspondence_distance_m <= 0.0) {
    result.error_code = "invalid_icp_options";
    return result;
  }
  if (correspondences.size() < min_correspondences) {
    result.status = ResultStatus::InsufficientCorrespondences;
    result.error_code = "insufficient_correspondences";
    return result;
  }

  const double maximum_squared_distance =
      max_correspondence_distance_m * max_correspondence_distance_m;
  result.correspondences.reserve(correspondences.size());
  int previous_query = -1;
  for (const pcl::Correspondence& correspondence : correspondences) {
    if (correspondence.index_query < 0 || correspondence.index_match < 0 ||
        static_cast<std::size_t>(correspondence.index_query) >= source_current.size() ||
        static_cast<std::size_t>(correspondence.index_match) >= target.size()) {
      result.error_code = "correspondence_index_out_of_range";
      result.correspondences.clear();
      return result;
    }
    if (correspondence.index_query <= previous_query) {
      result.error_code = "duplicate_or_unsorted_query_index";
      result.correspondences.clear();
      return result;
    }
    if (!std::isfinite(correspondence.distance) || correspondence.distance < 0.0f ||
        static_cast<double>(correspondence.distance) > maximum_squared_distance + 1e-6) {
      result.error_code = "invalid_search_squared_distance";
      result.correspondences.clear();
      return result;
    }
    const Eigen::Vector3f delta =
        source_current[static_cast<std::size_t>(correspondence.index_query)]
            .getVector3fMap() -
        target[static_cast<std::size_t>(correspondence.index_match)].getVector3fMap();
    const double recomputed = static_cast<double>(delta.squaredNorm());
    const double tolerance = std::max(1e-6, recomputed * 1e-5);
    if (std::abs(recomputed - static_cast<double>(correspondence.distance)) > tolerance) {
      result.error_code = "search_squared_distance_mismatch";
      result.correspondences.clear();
      return result;
    }
    result.correspondences.push_back(correspondence);
    previous_query = correspondence.index_query;
  }
  result.status = ResultStatus::Estimated;
  result.error_code = "none";
  return result;
}

}  // namespace scan_odometry
