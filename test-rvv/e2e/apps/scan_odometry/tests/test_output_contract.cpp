// ScanOdometry Phase 4 输出与计时合同测试。
//
// 覆盖：完整 JSONL 字段集合与稳定性、非 estimated 时 MSE 字段输出 null、真值误差 null 语义、
// 互斥 stage 聚合与闭合、A+B 唯一性、归因视图二分、以及“应用不自报 hit / serialization_ms /
// outer_wall_clock_ms”。测试只证明 developer-preview correctness（开发预览正确性），不构成
// 正式 build identity、RVV 命中或性能证据。

#include "scan_odometry/serialization.h"

#include <gtest/gtest.h>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <limits>
#include <optional>
#include <stdexcept>
#include <string>

namespace {

using scan_odometry::AttributionTiming;
using scan_odometry::FrameIdentity;
using scan_odometry::Mode;
using scan_odometry::OutputRecord;
using scan_odometry::ResultStatus;
using scan_odometry::StageTiming;
using scan_odometry::TruthError;

FrameIdentity makeIdentity() {
  FrameIdentity value;
  value.dataset_id = "scan-odometry-synthetic-standard";
  value.frame_pair_id = "scan-odometry-synthetic-standard:0:source-a->target-a";
  value.sequence_index = 0;
  value.source_frame_id = "source-a";
  value.target_frame_id = "target-a";
  value.source_cloud_sha256 = std::string(64, '1');
  value.target_cloud_sha256 = std::string(64, '2');
  value.correspondence_sha256 = std::nullopt;
  value.source_sha256 = std::string(64, 'a');
  value.target_sha256 = std::string(64, '2');
  return value;
}

OutputRecord estimatedRecord() {
  OutputRecord record;
  record.identity = makeIdentity();
  record.result.mode = Mode::PclIcp;
  record.result.status = ResultStatus::Estimated;
  record.result.error_code = "none";
  record.result.eligible = true;
  record.result.search_call_attempted = true;
  record.result.call_attempted = true;
  record.result.converged = true;
  record.result.has_estimated_pose = true;
  record.result.estimated_pose = Eigen::Matrix4f::Identity();
  record.result.correspondence_count = 20;
  record.result.iteration_count = 2;
  record.result.source_transform_call_count = 3;
  record.result.mean_squared_residual_m2 = 1e-12;
  record.result.last_search_mean_squared_distance_m2 = 4e-2;
  record.stage.io_ms = 0.4;
  record.stage.load_decode_ms = 0.3;
  record.stage.validate_prepare_ms = 0.2;
  record.stage.correspondence_build_ms = 1.5;
  record.stage.rigid_svd_ms = 0.5;
  record.stage.source_transform_ms = 0.1;
  record.stage.residual_quality_ms = 0.1;
  record.stage.orchestration_ms = 0.2;
  record.stage.full_e2e_ms = 3.3;
  record.result.timing.registration_total_ms = 2.0;
  record.attribution.io_ms = 0.4;
  record.attribution.pcl_call_ms = 2.0;
  record.attribution.app_bookkeeping_ms = 0.9;
  record.attribution.full_e2e_ms = 3.3;
  return record;
}

std::size_t countOccurrences(const std::string& text, const std::string& needle) {
  std::size_t count = 0;
  for (std::size_t position = text.find(needle); position != std::string::npos;
       position = text.find(needle, position + needle.size())) {
    ++count;
  }
  return count;
}

}  // namespace

TEST(Phase4Serialization, EstimatedRecordEmitsFullStableFieldSet) {
  const OutputRecord record = estimatedRecord();
  const std::string json = scan_odometry::serializeOutputJsonl(record);

  for (const std::string& field : {"\"dataset_id\"", "\"frame_pair_id\"",
                                   "\"sequence_index\"", "\"source_sha256\"",
                                   "\"target_sha256\"", "\"source_frame_id\"",
                                   "\"target_frame_id\"", "\"source_cloud_sha256\"",
                                   "\"target_cloud_sha256\"", "\"correspondence_sha256\""}) {
    EXPECT_NE(json.find(field), std::string::npos) << field;
  }
  for (const std::string& field : {"\"mode\":\"pcl_icp\"", "\"status\":\"estimated\"",
                                   "\"converged\":true", "\"eligible\":true",
                                   "\"search_call_attempted\":true", "\"call_attempted\":true",
                                   "\"iteration_count\":2", "\"correspondence_count\":20"}) {
    EXPECT_NE(json.find(field), std::string::npos) << field;
  }
  // 成功结果必须写出真实位姿数组，不能退化成 null。该断言原属 Phase 2 的最小输出测试，
  // 随旧接口删除迁移到这里，避免丢失“成功即非 null 位姿”的覆盖。
  EXPECT_NE(json.find("\"estimated_pose\":["), std::string::npos);
  for (const std::string& field : {"\"stage_ms\"", "\"io_ms\"", "\"load_decode_ms\"",
                                   "\"validate_prepare_ms\"", "\"correspondence_build_ms\"",
                                   "\"rigid_svd_ms\"", "\"source_transform_ms\"",
                                   "\"residual_quality_ms\"",
                                   "\"orchestration_ms\"", "\"pcl_call_ms\"",
                                   "\"app_bookkeeping_ms\"", "\"full_e2e_ms\"",
                                   "\"registration_total_ms\""}) {
    EXPECT_NE(json.find(field), std::string::npos) << field;
  }
  // 应用不得自报 hit 或进程外成本。
  EXPECT_EQ(json.find("\"hit\""), std::string::npos);
  EXPECT_EQ(json.find("\"serialization_ms\""), std::string::npos);
  EXPECT_EQ(json.find("\"outer_wall_clock_ms\""), std::string::npos);
  // 无真值时误差必须为 null，而不是 0。
  EXPECT_NE(json.find("\"rotation_error_rad\":null"), std::string::npos);
  EXPECT_NE(json.find("\"translation_error_m\":null"), std::string::npos);
}

TEST(Phase4Serialization, NonEstimatedStatusEmitsNullForBothMseFields) {
  // Phase 4 合同：非 estimated 时两个 MSE 字段必须是 null，不能与“零残差完美拟合”混淆。
  const ResultStatus failing[] = {
      ResultStatus::InvalidInput,
      ResultStatus::InsufficientCorrespondences,
      ResultStatus::Degenerate,
      ResultStatus::MaxIterationsReached,
  };
  for (const ResultStatus status : failing) {
    OutputRecord record = estimatedRecord();
    record.result.status = status;
    record.result.converged = false;
    record.result.has_estimated_pose = false;
    // 故意保留 0.0 默认值，验证序列化器按 status 输出 null 而不是打印 0。
    record.result.mean_squared_residual_m2 = 0.0;
    record.result.last_search_mean_squared_distance_m2 = 0.0;

    const std::string json = scan_odometry::serializeOutputJsonl(record);
    const std::string label = scan_odometry::resultStatusName(status);
    EXPECT_NE(json.find("\"estimated_pose\":null"), std::string::npos) << label;
    EXPECT_NE(json.find("\"mean_squared_residual_m2\":null"), std::string::npos) << label;
    EXPECT_NE(json.find("\"last_search_mean_squared_distance_m2\":null"), std::string::npos)
        << label;
    // 同时确认没有把 0.0 当作“完美拟合”写出去。
    EXPECT_EQ(json.find("\"mean_squared_residual_m2\":0"), std::string::npos) << label;
    EXPECT_EQ(json.find("\"last_search_mean_squared_distance_m2\":0"), std::string::npos)
        << label;
  }
}

TEST(Phase4Serialization, EstimatedStatusKeepsFiniteMseValuesAndTruthErrors) {
  OutputRecord record = estimatedRecord();
  record.truth_error.present = true;
  record.truth_error.rotation_error_rad = 0.01;
  record.truth_error.translation_error_m = 0.02;

  const std::string json = scan_odometry::serializeOutputJsonl(record);
  EXPECT_EQ(json.find("\"mean_squared_residual_m2\":null"), std::string::npos);
  EXPECT_EQ(json.find("\"last_search_mean_squared_distance_m2\":null"), std::string::npos);
  EXPECT_NE(json.find("\"rotation_error_rad\":0.01"), std::string::npos);
  EXPECT_NE(json.find("\"translation_error_m\":0.02"), std::string::npos);
}

TEST(Phase4Serialization, RejectsNonFiniteOrNegativeTruthErrors) {
  OutputRecord nan_error = estimatedRecord();
  nan_error.truth_error.present = true;
  nan_error.truth_error.rotation_error_rad = std::numeric_limits<double>::quiet_NaN();
  nan_error.truth_error.translation_error_m = 0.02;
  EXPECT_THROW(scan_odometry::serializeOutputJsonl(nan_error), std::invalid_argument);

  OutputRecord negative_error = estimatedRecord();
  negative_error.truth_error.present = true;
  negative_error.truth_error.rotation_error_rad = 0.01;
  negative_error.truth_error.translation_error_m = -0.02;
  EXPECT_THROW(scan_odometry::serializeOutputJsonl(negative_error), std::invalid_argument);
}

TEST(Phase4Serialization, StageAndAttributionViewsAreSeparateAndClosed) {
  const OutputRecord record = estimatedRecord();
  const StageTiming& stage = record.stage;
  const double stage_sum = stage.io_ms + stage.load_decode_ms + stage.validate_prepare_ms +
                           stage.correspondence_build_ms + stage.rigid_svd_ms +
                           stage.source_transform_ms + stage.residual_quality_ms +
                           stage.orchestration_ms;
  const double tolerance = std::max(0.05, stage.full_e2e_ms * 0.05);
  EXPECT_LE(std::abs(stage_sum - stage.full_e2e_ms), tolerance);

  const AttributionTiming& attribution = record.attribution;
  EXPECT_DOUBLE_EQ(attribution.full_e2e_ms, stage.full_e2e_ms);
  EXPECT_LE(std::abs(attribution.io_ms + attribution.pcl_call_ms +
                         attribution.app_bookkeeping_ms - attribution.full_e2e_ms),
            tolerance);

  // A+B 只由 correspondence build 与 rigid SVD 组成。
  EXPECT_DOUBLE_EQ(record.result.timing.registration_total_ms,
                   stage.correspondence_build_ms + stage.rigid_svd_ms);

  // 同一段 wall-clock 不得在两个视图里被重复累加：每个计时 key 恰好出现一次。
  const std::string json = scan_odometry::serializeOutputJsonl(record);
  for (const std::string& key : {"\"io_ms\"", "\"full_e2e_ms\"", "\"correspondence_build_ms\"",
                                 "\"rigid_svd_ms\"", "\"pcl_call_ms\"",
                                 "\"app_bookkeeping_ms\""}) {
    EXPECT_EQ(countOccurrences(json, key), 1u) << key;
  }
}

TEST(Phase4Serialization, RejectsNonFiniteAndNegativeTiming) {
  OutputRecord record = estimatedRecord();
  record.stage.full_e2e_ms = std::numeric_limits<double>::quiet_NaN();
  EXPECT_THROW(scan_odometry::serializeOutputJsonl(record), std::invalid_argument);

  OutputRecord negative = estimatedRecord();
  negative.stage.rigid_svd_ms = -1.0;
  EXPECT_THROW(scan_odometry::serializeOutputJsonl(negative), std::invalid_argument);
}

TEST(Phase4Serialization, OutputIsSingleLineJsonlWithoutEmbeddedNewline) {
  const std::string json = scan_odometry::serializeOutputJsonl(estimatedRecord());
  EXPECT_EQ(json.find('\n'), std::string::npos);
  EXPECT_EQ(json.front(), '{');
  EXPECT_EQ(json.back(), '}');
}

TEST(Phase4TimingAggregation, CovarianceRankBelongsToValidatePrepare) {
  scan_odometry::PipelineTiming timing;
  timing.validate_prepare_ms = 1.0;
  timing.covariance_rank_ms = 2.0;
  timing.residual_calculation_ms = 3.0;
  timing.convergence_check_ms = 4.0;
  timing.correspondence_build_ms = 5.0;
  timing.rigid_svd_ms = 6.0;
  timing.full_e2e_ms = 100.0;

  const StageTiming stage = scan_odometry::aggregateStageTiming(timing);
  // covariance rank 并入 validate_prepare，不再单独成为对外 stage。
  EXPECT_DOUBLE_EQ(stage.validate_prepare_ms, 3.0);
  // residual 计算与收敛判定共同构成 residual_quality。
  EXPECT_DOUBLE_EQ(stage.residual_quality_ms, 7.0);
  // A 与 B 保持独立，不吸收其它区间。
  EXPECT_DOUBLE_EQ(stage.correspondence_build_ms, 5.0);
  EXPECT_DOUBLE_EQ(stage.rigid_svd_ms, 6.0);
  // 余项闭合，且不把差额藏进 A/B。
  EXPECT_DOUBLE_EQ(stage.orchestration_ms,
                   100.0 - (3.0 + 5.0 + 6.0 + 7.0));
}

TEST(Phase4TimingAggregation, AttributionSplitsPclCallAndBookkeeping) {
  scan_odometry::PipelineTiming timing;
  timing.io_ms = 1.0;
  timing.pcl_call_ms = 4.0;
  timing.full_e2e_ms = 10.0;

  const AttributionTiming attribution = scan_odometry::aggregateAttributionTiming(timing);
  EXPECT_DOUBLE_EQ(attribution.pcl_call_ms, 4.0);
  EXPECT_DOUBLE_EQ(attribution.app_bookkeeping_ms, 5.0);
  EXPECT_DOUBLE_EQ(attribution.io_ms + attribution.pcl_call_ms +
                       attribution.app_bookkeeping_ms,
                   attribution.full_e2e_ms);
}
