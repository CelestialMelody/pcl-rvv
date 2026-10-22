// ScanOdometry Phase 2 provided pipeline 合同测试。
//
// 本文件直接调用应用实现，验证 correspondence-pair（对应关系点对）入口到 PCL 刚体
// TransformationEstimationSVD 的完整 app-local 路径。测试只证明 developer-preview
// correctness（开发预览正确性），不证明正式 build identity、RVV 命中或性能。

#include "scan_odometry/cli.h"
#include "scan_odometry/pipeline.h"

#include <pcl/common/transforms.h>

#include <gtest/gtest.h>

#include <cmath>
#include <cstdint>
#include <limits>
#include <map>
#include <stdexcept>
#include <string>
#include <vector>

namespace {

std::map<std::string, std::string> parseCli(std::initializer_list<std::string> values)
{
  std::vector<std::string> storage(values);
  std::vector<char*> argv;
  argv.reserve(storage.size());
  for (std::string& value : storage) argv.push_back(value.data());
  return scan_odometry::cli::parseArguments(static_cast<int>(argv.size()), argv.data());
}

TEST(ScanOdometryCli, AcceptsCorrectnessTimingMode)
{
  const auto arguments = parseCli({"scan_odometry", "provided", "--timing-mode", "correctness"});
  EXPECT_EQ(arguments.at("--timing-mode"), "correctness");
}

TEST(ScanOdometryCli, AcceptsPerformanceTimingMode)
{
  const auto arguments = parseCli({"scan_odometry", "pcl_icp", "--timing-mode", "performance"});
  EXPECT_EQ(arguments.at("--timing-mode"), "performance");
}

TEST(ScanOdometryCli, RejectsMalformedTimingModeArguments)
{
  EXPECT_THROW(parseCli({"scan_odometry", "provided", "--timing-mode"}), std::invalid_argument);
  EXPECT_THROW(parseCli({"scan_odometry", "provided", "--timing-mode", "correctness",
                         "--timing-mode", "performance"}), std::invalid_argument);
  EXPECT_THROW(parseCli({"scan_odometry", "provided", "--timing-mode", "diagnostic"}),
               std::invalid_argument);
}

TEST(ScanOdometryCli, PreservesArgumentsWithoutTimingMode)
{
  const auto arguments = parseCli({"scan_odometry", "provided", "--dataset-id", "fixture"});
  EXPECT_EQ(arguments.at("--mode"), "provided");
  EXPECT_EQ(arguments.at("--dataset-id"), "fixture");
  EXPECT_EQ(arguments.count("--timing-mode"), 0u);
}

using scan_odometry::Cloud;
using scan_odometry::CorrespondenceRow;
using scan_odometry::PipelineResult;
using scan_odometry::Point;
using scan_odometry::ProvidedOptions;
using scan_odometry::ResultStatus;

struct Lcg {
  std::uint64_t state;
  explicit Lcg(std::uint64_t seed) : state(seed) {}
  double nextUnit() {
    state = state * 6364136223846793005ULL + 1442695040888963407ULL;
    return static_cast<double>((state >> 11) & ((1ULL << 53) - 1)) /
           double(1ULL << 53);
  }
  double nextRange(double lo, double hi) { return lo + (hi - lo) * nextUnit(); }
};

Cloud makeCloud(int count, std::uint64_t seed) {
  Lcg rng(seed);
  Cloud cloud;
  cloud.reserve(count);
  for (int i = 0; i < count; ++i) {
    cloud.push_back(Point(float(rng.nextRange(-8.0, 8.0)),
                          float(rng.nextRange(-8.0, 8.0)),
                          float(rng.nextRange(-2.0, 2.0))));
  }
  cloud.width = static_cast<std::uint32_t>(cloud.size());
  cloud.height = 1;
  cloud.is_dense = true;
  return cloud;
}

Cloud makePlanarCloud(int count) {
  Cloud cloud;
  for (int i = 0; i < count; ++i) {
    cloud.push_back(Point(float(i % 5) - 2.0f, float(i / 5) - 1.5f, 0.0f));
  }
  cloud.width = static_cast<std::uint32_t>(cloud.size());
  cloud.height = 1;
  cloud.is_dense = true;
  return cloud;
}

Cloud makeCollinearCloud(int count) {
  Cloud cloud;
  for (int i = 0; i < count; ++i) {
    const float value = 0.25f * float(i);
    cloud.push_back(Point(value, 2.0f * value, -0.5f * value));
  }
  cloud.width = static_cast<std::uint32_t>(cloud.size());
  cloud.height = 1;
  cloud.is_dense = true;
  return cloud;
}

Cloud makeCoincidentCloud(int count) {
  Cloud cloud;
  for (int i = 0; i < count; ++i) cloud.push_back(Point(1.0f, -2.0f, 0.5f));
  cloud.width = static_cast<std::uint32_t>(cloud.size());
  cloud.height = 1;
  cloud.is_dense = true;
  return cloud;
}

Eigen::Matrix4f rigid(float radians, const Eigen::Vector3f& translation) {
  Eigen::Matrix4f transform = Eigen::Matrix4f::Identity();
  const float cosine = std::cos(radians);
  const float sine = std::sin(radians);
  transform(0, 0) = cosine;
  transform(0, 1) = -sine;
  transform(1, 0) = sine;
  transform(1, 1) = cosine;
  transform.block<3, 1>(0, 3) = translation;
  return transform;
}

Cloud transformed(const Cloud& source, const Eigen::Matrix4f& transform) {
  Cloud target;
  pcl::transformPointCloud(source, target, transform);
  target.width = static_cast<std::uint32_t>(target.size());
  target.height = 1;
  target.is_dense = true;
  return target;
}

std::vector<CorrespondenceRow> rowsFor(const Cloud& source,
                                       const Cloud& target,
                                       const std::vector<int>& indices = {}) {
  std::vector<CorrespondenceRow> rows;
  if (indices.empty()) {
    rows.reserve(source.size());
    for (std::size_t index = 0; index < source.size(); ++index) {
      const Eigen::Vector3f delta = source[index].getVector3fMap() -
                                    target[index].getVector3fMap();
      rows.push_back({static_cast<int>(index), static_cast<int>(index), delta.squaredNorm()});
    }
    return rows;
  }
  rows.reserve(indices.size());
  for (const int index : indices) {
    const Eigen::Vector3f delta = source[index].getVector3fMap() -
                                  target[index].getVector3fMap();
    rows.push_back({index, index, delta.squaredNorm()});
  }
  return rows;
}

void expectRigidNear(const Eigen::Matrix4f& actual,
                     const Eigen::Matrix4f& expected,
                     double tolerance = 1e-4) {
  EXPECT_LT(double((actual.block<3, 3>(0, 0) - expected.block<3, 3>(0, 0)).norm()),
            tolerance);
  EXPECT_LT(double((actual.block<3, 1>(0, 3) - expected.block<3, 1>(0, 3)).norm()),
            tolerance);
}

}  // namespace

TEST(ProvidedPipeline, RecoversKnownRigidTransformThroughCorrespondenceOverload) {
  const Cloud source = makeCloud(24, 0x5eed1234ULL);
  const Eigen::Matrix4f truth = rigid(0.08f, Eigen::Vector3f(0.2f, -0.1f, 0.04f));
  const Cloud target = transformed(source, truth);
  const PipelineResult result =
      scan_odometry::runProvided(source, target, rowsFor(source, target), ProvidedOptions{});

  ASSERT_EQ(result.status, ResultStatus::Estimated);
  EXPECT_TRUE(result.eligible);
  EXPECT_FALSE(result.search_call_attempted);
  EXPECT_TRUE(result.call_attempted);
  ASSERT_TRUE(result.has_estimated_pose);
  expectRigidNear(result.estimated_pose, truth);
  EXPECT_LT(result.mean_squared_residual_m2, 1e-8);
  EXPECT_EQ(result.correspondence_count, source.size());
}

TEST(ProvidedPipeline, RigidSvdDoesNotAbsorbScale) {
  const Cloud source = makeCloud(24, 0xabcdef01ULL);
  Cloud target = source;
  for (Point& point : target) {
    point.x *= 2.0f;
    point.y *= 2.0f;
    point.z *= 2.0f;
  }
  ProvidedOptions options;
  options.residual_max_m2 = 1e6;
  const PipelineResult result =
      scan_odometry::runProvided(source, target, rowsFor(source, target), options);
  ASSERT_EQ(result.status, ResultStatus::Estimated);
  const Eigen::Matrix3f rotation = result.estimated_pose.block<3, 3>(0, 0);
  EXPECT_NEAR(double(rotation.determinant()), 1.0, 1e-4);
  EXPECT_LT(double((rotation.transpose() * rotation - Eigen::Matrix3f::Identity()).norm()),
            1e-4);
  EXPECT_GT(result.mean_squared_residual_m2, 1.0);
}

TEST(ProvidedPipeline, OutlierAndDropoutSucceedWhenValidRowsRemain) {
  const Cloud source = makeCloud(24, 0x10203040ULL);
  const Eigen::Matrix4f truth = rigid(0.04f, Eigen::Vector3f(0.1f, 0.03f, -0.02f));
  Cloud outlier_target = transformed(source, truth);
  outlier_target[23].x += 50.0f;
  const std::vector<int> outlier_indices = {
      0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22};
  const PipelineResult outlier = scan_odometry::runProvided(
      source, outlier_target, rowsFor(source, outlier_target, outlier_indices), ProvidedOptions{});
  ASSERT_EQ(outlier.status, ResultStatus::Estimated);
  expectRigidNear(outlier.estimated_pose, truth);

  const Cloud target = transformed(source, truth);
  const std::vector<int> dropout_indices = {
      0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15};
  const PipelineResult dropout = scan_odometry::runProvided(
      source, target, rowsFor(source, target, dropout_indices), ProvidedOptions{});
  ASSERT_EQ(dropout.status, ResultStatus::Estimated);
  expectRigidNear(dropout.estimated_pose, truth);
}

TEST(ProvidedPipeline, PlanarNonCollinearSucceedsButRankBelowTwoFails) {
  const Eigen::Matrix4f truth = rigid(0.05f, Eigen::Vector3f(0.2f, -0.1f, 0.3f));
  const Cloud planar = makePlanarCloud(20);
  const Cloud planar_target = transformed(planar, truth);
  const PipelineResult planar_result = scan_odometry::runProvided(
      planar, planar_target, rowsFor(planar, planar_target), ProvidedOptions{});
  ASSERT_EQ(planar_result.status, ResultStatus::Estimated);
  expectRigidNear(planar_result.estimated_pose, truth);

  for (const Cloud& degenerate : {makeCollinearCloud(20), makeCoincidentCloud(20)}) {
    const Cloud target = transformed(degenerate, truth);
    const PipelineResult result = scan_odometry::runProvided(
        degenerate, target, rowsFor(degenerate, target), ProvidedOptions{});
    EXPECT_EQ(result.status, ResultStatus::Degenerate);
    EXPECT_TRUE(result.eligible);
    EXPECT_FALSE(result.search_call_attempted);
    EXPECT_FALSE(result.call_attempted);
    EXPECT_FALSE(result.has_estimated_pose);
  }
}

TEST(ProvidedPipeline, InvalidCloudsAndTooFewRowsFailBeforePclCall) {
  const Cloud valid = makeCloud(20, 0x55667788ULL);
  const Cloud target = transformed(valid, rigid(0.02f, Eigen::Vector3f(0.1f, 0.0f, 0.0f)));

  Cloud empty;
  empty.is_dense = true;
  EXPECT_EQ(scan_odometry::runProvided(empty, target, {}, ProvidedOptions{}).status,
            ResultStatus::InvalidInput);
  Cloud non_dense = valid;
  non_dense.is_dense = false;
  EXPECT_EQ(scan_odometry::runProvided(non_dense, target, rowsFor(valid, target), ProvidedOptions{}).status,
            ResultStatus::InvalidInput);
  Cloud non_finite = valid;
  non_finite[0].x = std::numeric_limits<float>::quiet_NaN();
  EXPECT_EQ(scan_odometry::runProvided(non_finite, target, rowsFor(valid, target), ProvidedOptions{}).status,
            ResultStatus::InvalidInput);

  const std::vector<int> too_few = {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14};
  const PipelineResult insufficient = scan_odometry::runProvided(
      valid, target, rowsFor(valid, target, too_few), ProvidedOptions{});
  EXPECT_EQ(insufficient.status, ResultStatus::InsufficientCorrespondences);
  EXPECT_FALSE(insufficient.search_call_attempted);
  EXPECT_FALSE(insufficient.call_attempted);
}

TEST(ProvidedPipeline, InvalidIndicesAndDuplicateQueriesFailDeterministically) {
  const Cloud source = makeCloud(20, 0x99887766ULL);
  const Cloud target = transformed(source, rigid(0.03f, Eigen::Vector3f(0.1f, 0.0f, 0.0f)));
  std::vector<CorrespondenceRow> invalid = rowsFor(source, target);
  invalid.back().match_index = 999;
  const PipelineResult out_of_range =
      scan_odometry::runProvided(source, target, invalid, ProvidedOptions{});
  EXPECT_EQ(out_of_range.status, ResultStatus::InvalidInput);
  EXPECT_EQ(out_of_range.error_code, "correspondence_index_out_of_range");

  std::vector<CorrespondenceRow> duplicate = rowsFor(source, target);
  duplicate.back().query_index = duplicate[duplicate.size() - 2].query_index;
  const PipelineResult repeated =
      scan_odometry::runProvided(source, target, duplicate, ProvidedOptions{});
  EXPECT_EQ(repeated.status, ResultStatus::InvalidInput);
  EXPECT_EQ(repeated.error_code, "duplicate_or_unsorted_query_index");
}

TEST(ProvidedPipeline, AcceptsFloatRoundTripDistanceAtLargeMagnitude) {
  const Cloud source = makeCloud(20, 0xface1234ULL);
  const Cloud target = transformed(source, rigid(0.02f, Eigen::Vector3f(25.0f, 0.0f, 0.0f)));
  auto rows = rowsFor(source, target);
  // The fixture TSV is written from higher-precision coordinates, while the app loads PointXYZ
  // float values. A small large-magnitude rounding delta remains valid input, but an obvious
  // distance error must still fail through the absolute/relative tolerance contract.
  rows.back().squared_distance += 2.0e-5;
  const PipelineResult accepted =
      scan_odometry::runProvided(source, target, rows, ProvidedOptions{});
  EXPECT_EQ(accepted.status, ResultStatus::Estimated);
}

TEST(ProvidedPipeline, UnknownModeIsRejected) {
  EXPECT_EQ(scan_odometry::parseMode("provided"), scan_odometry::Mode::Provided);
  EXPECT_EQ(scan_odometry::parseMode("pcl_icp"), scan_odometry::Mode::PclIcp);
  EXPECT_THROW(scan_odometry::parseMode("ordered_fixture"), std::invalid_argument);
}

// Phase 4 计时合同：provided 的 A 是 TSV row 校验与 PCL correspondences 构造，不是 0；
// A+B 只由 correspondence build 与 rigid SVD 组成，source transform 不计入。
TEST(ProvidedPipeline, CorrespondenceBuildIsMeasuredAndExcludedFromSourceTransform) {
  const Cloud source = makeCloud(24, 0x2468ace0ULL);
  const Eigen::Matrix4f truth = rigid(0.05f, Eigen::Vector3f(0.15f, -0.05f, 0.03f));
  const Cloud target = transformed(source, truth);
  const PipelineResult result =
      scan_odometry::runProvided(source, target, rowsFor(source, target), ProvidedOptions{});

  ASSERT_EQ(result.status, ResultStatus::Estimated);
  // A 覆盖 row 校验与对应关系构造，必须是可测量的非零区间。
  EXPECT_GT(result.timing.correspondence_build_ms, 0.0);
  EXPECT_GT(result.timing.rigid_svd_ms, 0.0);
  // provided 只做一次 final transform，且不计入 A+B。
  EXPECT_EQ(result.source_transform_call_count, 1u);
  EXPECT_DOUBLE_EQ(result.timing.registration_total_ms,
                   result.timing.correspondence_build_ms + result.timing.rigid_svd_ms);
}
