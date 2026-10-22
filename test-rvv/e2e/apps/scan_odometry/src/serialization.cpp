// ScanOdometry 机器 JSONL 输出与计时聚合实现（Phase 4）。
//
// 计时归属在此冻结，pipeline 只负责累加组件区间，不决定对外 stage 视图：
//   covariance_rank_ms                             -> validate_prepare_ms
//   residual_calculation_ms + convergence_check_ms  -> residual_quality_ms
//   correspondence_build_ms + rigid_svd_ms          -> registration_total_ms (A+B)
// `orchestration_ms` 与 `app_bookkeeping_ms` 作为余项计算，保证两个视图各自闭合。

#include "scan_odometry/serialization.h"

#include <algorithm>
#include <cmath>
#include <functional>
#include <iomanip>
#include <sstream>
#include <stdexcept>

namespace scan_odometry {
namespace {

constexpr double kMinimumClosureToleranceMs = 0.05;

double closureTolerance(double full_e2e_ms)
{
  return std::max(kMinimumClosureToleranceMs, full_e2e_ms * 0.05);
}

void requireFiniteNonNegative(double value, const char* field)
{
  if (!std::isfinite(value) || value < 0.0) {
    throw std::invalid_argument(std::string("invalid timing value: ") + field);
  }
}

void requireFiniteNonNegative(const StageTiming& timing)
{
  requireFiniteNonNegative(timing.io_ms, "stage.io_ms");
  requireFiniteNonNegative(timing.load_decode_ms, "stage.load_decode_ms");
  requireFiniteNonNegative(timing.validate_prepare_ms, "stage.validate_prepare_ms");
  requireFiniteNonNegative(timing.correspondence_build_ms, "stage.correspondence_build_ms");
  requireFiniteNonNegative(timing.rigid_svd_ms, "stage.rigid_svd_ms");
  requireFiniteNonNegative(timing.source_transform_ms, "stage.source_transform_ms");
  requireFiniteNonNegative(timing.residual_quality_ms, "stage.residual_quality_ms");
  requireFiniteNonNegative(timing.orchestration_ms, "stage.orchestration_ms");
  requireFiniteNonNegative(timing.full_e2e_ms, "stage.full_e2e_ms");
}

void requireFiniteNonNegative(const AttributionTiming& timing)
{
  requireFiniteNonNegative(timing.io_ms, "attribution.io_ms");
  requireFiniteNonNegative(timing.pcl_call_ms, "attribution.pcl_call_ms");
  requireFiniteNonNegative(timing.app_bookkeeping_ms, "attribution.app_bookkeeping_ms");
  requireFiniteNonNegative(timing.full_e2e_ms, "attribution.full_e2e_ms");
}

void writeFinite(std::ostringstream& stream, double value)
{
  // 计时用固定小数位，避免科学计数法在不同解析器下造成身份漂移。
  stream << std::fixed << std::setprecision(6) << value;
}

void writeJsonString(std::ostringstream& stream, const std::string& value)
{
  stream << '"';
  for (const char character : value) {
    switch (character) {
      case '"':
        stream << "\\\"";
        break;
      case '\\':
        stream << "\\\\";
        break;
      case '\n':
        stream << "\\n";
        break;
      case '\r':
        stream << "\\r";
        break;
      case '\t':
        stream << "\\t";
        break;
      default:
        stream << character;
        break;
    }
  }
  stream << '"';
}

bool isSha256(const std::string& value)
{
  return value.size() == 64 &&
         std::all_of(value.begin(), value.end(), [](unsigned char character) {
           return (character >= '0' && character <= '9') ||
                  (character >= 'a' && character <= 'f');
         });
}

bool isAllZero(const std::string& value)
{
  return !value.empty() &&
         std::all_of(value.begin(), value.end(), [](char character) {
           return character == '0';
         });
}

void requireIdentity(const FrameIdentity& identity, Mode mode)
{
  if (identity.dataset_id.empty() || identity.frame_pair_id.empty() ||
      identity.source_frame_id.empty() || identity.target_frame_id.empty()) {
    throw std::invalid_argument("frame identity string fields must be non-empty");
  }
  for (const auto& field : {std::cref(identity.source_cloud_sha256),
                            std::cref(identity.target_cloud_sha256)}) {
    if (!isSha256(field.get()) || isAllZero(field.get()))
      throw std::invalid_argument("cloud identity must be a real lowercase SHA-256");
  }
  if (!isSha256(identity.source_sha256) || !isSha256(identity.target_sha256))
    throw std::invalid_argument("frame identity SHA-256 fields are invalid");
  if (identity.target_sha256 != identity.target_cloud_sha256)
    throw std::invalid_argument("target_sha256 must match target_cloud_sha256");
  if (mode == Mode::Provided) {
    if (!identity.correspondence_sha256.has_value() ||
        !isSha256(*identity.correspondence_sha256) ||
        isAllZero(*identity.correspondence_sha256)) {
      throw std::invalid_argument("provided correspondence identity must be a real SHA-256");
    }
  }
  else if (identity.correspondence_sha256.has_value()) {
    throw std::invalid_argument("pcl_icp correspondence identity must be null");
  }
}

void writePose(std::ostringstream& stream, const Eigen::Matrix4f& pose)
{
  stream << '[';
  for (int row = 0; row < 4; ++row) {
    for (int column = 0; column < 4; ++column) {
      if (row != 0 || column != 0)
        stream << ',';
      stream << pose(row, column);
    }
  }
  stream << ']';
}

}  // namespace

StageTiming aggregateStageTiming(const PipelineTiming& timing)
{
  StageTiming stage;
  stage.io_ms = timing.io_ms;
  stage.load_decode_ms = timing.load_decode_ms;
  // covariance rank 属于“校验与准备”区间，不单独成为对外 stage。
  stage.validate_prepare_ms = timing.validate_prepare_ms + timing.covariance_rank_ms;
  stage.correspondence_build_ms = timing.correspondence_build_ms;
  stage.rigid_svd_ms = timing.rigid_svd_ms;
  stage.source_transform_ms = timing.source_transform_ms;
  // residual 计算与收敛判定共同构成残差质量区间。
  stage.residual_quality_ms = timing.residual_calculation_ms + timing.convergence_check_ms;
  stage.full_e2e_ms = timing.full_e2e_ms;
  // 余项：使互斥 stage 之和闭合到 full E2E，且不把差额藏进 A/B。
  const double accounted = stage.io_ms + stage.load_decode_ms + stage.validate_prepare_ms +
                           stage.correspondence_build_ms + stage.rigid_svd_ms +
                           stage.source_transform_ms + stage.residual_quality_ms;
  stage.orchestration_ms = std::max(0.0, stage.full_e2e_ms - accounted);
  return stage;
}

AttributionTiming aggregateAttributionTiming(const PipelineTiming& timing)
{
  AttributionTiming attribution;
  attribution.io_ms = timing.io_ms;
  attribution.pcl_call_ms = timing.pcl_call_ms;
  attribution.full_e2e_ms = timing.full_e2e_ms;
  const double accounted = attribution.io_ms + attribution.pcl_call_ms;
  attribution.app_bookkeeping_ms = std::max(0.0, attribution.full_e2e_ms - accounted);
  return attribution;
}

std::string serializeOutputJsonl(const OutputRecord& record)
{
  const PipelineResult& result = record.result;
  const bool estimated = result.status == ResultStatus::Estimated;

  requireIdentity(record.identity, result.mode);

  // 失败关闭：状态与位姿、收敛标记必须自洽，避免写出“失败但带有效位姿”的记录。
  if (estimated != result.has_estimated_pose)
    throw std::invalid_argument("status and has_estimated_pose disagree");
  if (estimated && !result.estimated_pose.allFinite())
    throw std::invalid_argument("estimated pose must be finite");
  if (!estimated && result.converged)
    throw std::invalid_argument("a non-estimated result cannot report converged");

  requireFiniteNonNegative(record.stage);
  requireFiniteNonNegative(record.attribution);
  requireFiniteNonNegative(result.mean_squared_residual_m2, "mean_squared_residual_m2");
  requireFiniteNonNegative(result.last_search_mean_squared_distance_m2,
                           "last_search_mean_squared_distance_m2");
  requireFiniteNonNegative(result.timing.registration_total_ms, "registration_total_ms");
  if (record.truth_error.present) {
    requireFiniteNonNegative(record.truth_error.rotation_error_rad,
                             "truth_error.rotation_error_rad");
    requireFiniteNonNegative(record.truth_error.translation_error_m,
                             "truth_error.translation_error_m");
  }

  // A+B 严格等于 correspondence build 与 rigid SVD 之和。
  const double expected_total =
      record.stage.correspondence_build_ms + record.stage.rigid_svd_ms;
  if (std::abs(result.timing.registration_total_ms - expected_total) > 1e-9)
    throw std::invalid_argument("registration_total_ms must equal A+B");

  // 两个视图描述同一段时间。
  if (std::abs(record.stage.full_e2e_ms - record.attribution.full_e2e_ms) > 1e-9)
    throw std::invalid_argument("stage and attribution full_e2e_ms must agree");

  const double tolerance = closureTolerance(record.stage.full_e2e_ms);
  const double stage_sum = record.stage.io_ms + record.stage.load_decode_ms +
                           record.stage.validate_prepare_ms +
                           record.stage.correspondence_build_ms + record.stage.rigid_svd_ms +
                           record.stage.source_transform_ms + record.stage.residual_quality_ms +
                           record.stage.orchestration_ms;
  if (std::abs(stage_sum - record.stage.full_e2e_ms) > tolerance)
    throw std::invalid_argument("exclusive stages do not close to full_e2e_ms");

  std::ostringstream stream;
  stream << std::setprecision(9) << std::boolalpha;
  stream << "{\"dataset_id\":";
  writeJsonString(stream, record.identity.dataset_id);
  stream << ",\"frame_pair_id\":";
  writeJsonString(stream, record.identity.frame_pair_id);
  stream << ",\"sequence_index\":" << record.identity.sequence_index
         << ",\"source_sha256\":";
  writeJsonString(stream, record.identity.source_sha256);
  stream << ",\"target_sha256\":";
  writeJsonString(stream, record.identity.target_sha256);
  stream << ",\"source_frame_id\":";
  writeJsonString(stream, record.identity.source_frame_id);
  stream << ",\"target_frame_id\":";
  writeJsonString(stream, record.identity.target_frame_id);
  stream << ",\"source_cloud_sha256\":";
  writeJsonString(stream, record.identity.source_cloud_sha256);
  stream << ",\"target_cloud_sha256\":";
  writeJsonString(stream, record.identity.target_cloud_sha256);
  stream << ",\"correspondence_sha256\":";
  if (record.identity.correspondence_sha256.has_value())
    writeJsonString(stream, *record.identity.correspondence_sha256);
  else
    stream << "null";

  stream << ",\"mode\":\"" << modeName(result.mode)
         << "\",\"status\":\"" << resultStatusName(result.status)
         << "\",\"error_code\":";
  writeJsonString(stream, result.error_code);
  stream << ",\"eligible\":" << result.eligible
         << ",\"search_call_attempted\":" << result.search_call_attempted
         << ",\"call_attempted\":" << result.call_attempted
         << ",\"converged\":" << result.converged
         << ",\"correspondence_count\":" << result.correspondence_count
         << ",\"iteration_count\":" << result.iteration_count
         << ",\"source_transform_call_count\":" << result.source_transform_call_count;

  stream << ",\"estimated_pose\":";
  if (result.has_estimated_pose)
    writePose(stream, result.estimated_pose);
  else
    stream << "null";

  // 非 estimated 时两个 MSE 字段为 null：默认 0.0 与“零残差完美拟合”不可区分。
  stream << ",\"mean_squared_residual_m2\":";
  if (estimated)
    stream << result.mean_squared_residual_m2;
  else
    stream << "null";
  stream << ",\"last_search_mean_squared_distance_m2\":";
  if (estimated)
    stream << result.last_search_mean_squared_distance_m2;
  else
    stream << "null";

  stream << ",\"rotation_error_rad\":";
  if (record.truth_error.present)
    stream << record.truth_error.rotation_error_rad;
  else
    stream << "null";
  stream << ",\"translation_error_m\":";
  if (record.truth_error.present)
    stream << record.truth_error.translation_error_m;
  else
    stream << "null";

  // 公共区间（io 与 full E2E）提升到顶层只写一次，两个视图不得重复累加。
  stream << ",\"io_ms\":";
  writeFinite(stream, record.stage.io_ms);
  stream << ",\"full_e2e_ms\":";
  writeFinite(stream, record.stage.full_e2e_ms);
  stream << ",\"registration_total_ms\":";
  writeFinite(stream, result.timing.registration_total_ms);

  stream << ",\"stage_ms\":{\"load_decode_ms\":";
  writeFinite(stream, record.stage.load_decode_ms);
  stream << ",\"validate_prepare_ms\":";
  writeFinite(stream, record.stage.validate_prepare_ms);
  stream << ",\"correspondence_build_ms\":";
  writeFinite(stream, record.stage.correspondence_build_ms);
  stream << ",\"rigid_svd_ms\":";
  writeFinite(stream, record.stage.rigid_svd_ms);
  stream << ",\"source_transform_ms\":";
  writeFinite(stream, record.stage.source_transform_ms);
  stream << ",\"residual_quality_ms\":";
  writeFinite(stream, record.stage.residual_quality_ms);
  stream << ",\"orchestration_ms\":";
  writeFinite(stream, record.stage.orchestration_ms);
  stream << '}';

  stream << ",\"attribution_ms\":{\"pcl_call_ms\":";
  writeFinite(stream, record.attribution.pcl_call_ms);
  stream << ",\"app_bookkeeping_ms\":";
  writeFinite(stream, record.attribution.app_bookkeeping_ms);
  stream << '}';

  stream << '}';
  return stream.str();
}

}  // namespace scan_odometry
