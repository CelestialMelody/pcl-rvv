/*
 * 本文件冻结 C++ 流水线行为合同。测试只调用公开接口或窄内部 helper，
 * 不用自建算法替代 PCL；权威体素身份测试实际调用 VoxelGrid 的叶布局 API。
 */

#include <gtest/gtest.h>

#include <boost/json.hpp>

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <limits>
#include <regex>
#include <string>
#include <vector>

#include <pcl/filters/voxel_grid.h>

#include "impl/canonical_identity.hpp"
#include "impl/voxel_provenance.hpp"
#include "impl/stable_ordering.hpp"
#include "lidar_ground_cluster/adapters.h"
#include "lidar_ground_cluster/metrics.h"
#include "lidar_ground_cluster/pipeline.h"
#include "lidar_ground_cluster/serialization.h"
#include "lidar_ground_cluster/types.h"

namespace lidar_ground_cluster {
namespace {

// SemanticKITTI 夹具位置由应用描述符决定；测试优先读取显式环境变量，再回退到应用目录。
// 这样目录迁移不需要在测试里写死多份路径，也不会回退到已经不存在的根级 data/fixtures。
std::filesystem::path semantickittiFixtureRoot() {
  if (const char* configured = std::getenv("PCL_E2E_SEMANTICKITTI_FIXTURE")) {
    if (*configured != '\0') return std::filesystem::path(configured);
  }
  return std::filesystem::current_path() /
         "apps/lidar_ground_cluster/data/fixtures/semantickitti-v1";
}

FrameInput makeFrame(const std::vector<std::array<float, 4>>& values) {
  FrameInput frame;
  frame.cloud.reset(new pcl::PointCloud<pcl::PointXYZI>);
  for (std::size_t index = 0; index < values.size(); ++index) {
    pcl::PointXYZI point;
    point.x = values[index][0];
    point.y = values[index][1];
    point.z = values[index][2];
    point.intensity = values[index][3];
    frame.cloud->push_back(point);
    frame.source_point_ids.push_back(static_cast<std::uint64_t>(index));
  }
  frame.truth = {TruthAvailability::Absent, TruthAvailability::Absent};
  frame.metadata = {"test-dataset", "frame-0000", std::string(64, 'a')};
  return frame;
}

PipelineConfig testConfig() {
  PipelineConfig config;
  config.roi = {-20.0F, 20.0F, -20.0F, 20.0F, -3.0F, 8.0F};
  config.leaf_size = 0.2F;
  config.sac_model = SacModel::Plane;
  config.sac_method = SacMethod::Ransac;
  config.sac_distance_threshold = 0.08;
  config.sac_max_iterations = 100;
  config.sac_seed_policy = SacSeedPolicy::PclFixed12345;
  config.cluster_tolerance = 0.7;
  config.cluster_min_size = 2;
  config.cluster_max_size = 1000;
  return config;
}

FrameInput makePipelineFrame() {
  std::vector<std::array<float, 4>> points;
  for (int x = -5; x <= 5; ++x) {
    for (int y = -5; y <= 5; ++y) {
      points.push_back({x * 0.35F, y * 0.35F, 0.0F, 0.1F});
    }
  }
  for (int i = 0; i < 8; ++i) {
    points.push_back({-2.0F + 0.08F * i, 2.0F, 1.0F + 0.04F * i, 0.8F});
    points.push_back({3.0F + 0.08F * i, -2.0F, 1.2F + 0.04F * i, 0.9F});
  }
  return makeFrame(points);
}

class SyntheticAdapterFixture {
 public:
  SyntheticAdapterFixture()
      : root_(std::filesystem::temp_directory_path() /
              "pcl-lidar-adapter-fixture") {
    std::filesystem::remove_all(root_);
    std::filesystem::create_directories(root_);
    const std::filesystem::path source_root =
        std::filesystem::current_path() / "data/generated/synthetic-v1";
    pcd_ = root_ / "frame-0000.pcd";
    truth_ = root_ / "frame-0000.truth.json";
    std::filesystem::copy_file(source_root / "frames/frame-0000.pcd", pcd_);
    std::filesystem::copy_file(source_root / "truth/frame-0000.truth.json",
                               truth_);
  }

  ~SyntheticAdapterFixture() { std::filesystem::remove_all(root_); }

  boost::json::object readTruth() const {
    std::ifstream stream(truth_);
    std::string text{std::istreambuf_iterator<char>(stream),
                     std::istreambuf_iterator<char>()};
    return boost::json::parse(text).as_object();
  }

  void writeTruth(const boost::json::object& truth) const {
    std::ofstream stream(truth_, std::ios::trunc);
    stream << boost::json::serialize(truth) << '\n';
  }

  void setFirstIntensity(float value) const {
    std::ifstream input(pcd_, std::ios::binary);
    std::vector<char> bytes{std::istreambuf_iterator<char>(input),
                            std::istreambuf_iterator<char>()};
    const std::string marker = "DATA binary\n";
    const auto found = std::search(bytes.begin(), bytes.end(), marker.begin(),
                                   marker.end());
    ASSERT_NE(found, bytes.end());
    const std::size_t offset =
        static_cast<std::size_t>(found - bytes.begin()) + marker.size() + 12U;
    std::uint32_t bits = 0;
    static_assert(sizeof(bits) == sizeof(value));
    std::memcpy(&bits, &value, sizeof(bits));
    for (std::size_t byte = 0; byte < 4; ++byte) {
      bytes.at(offset + byte) =
          static_cast<char>((bits >> (byte * 8U)) & 0xffU);
    }
    std::ofstream output(pcd_, std::ios::binary | std::ios::trunc);
    output.write(bytes.data(), static_cast<std::streamsize>(bytes.size()));
  }

  FrameSpec spec() const {
    return {pcd_, truth_,
            {"synthetic-v1", "frame-0000",
             identity::combinedSourceSha256(pcd_, truth_)},
            {TruthAvailability::Required, TruthAvailability::Required}};
  }

 private:
  std::filesystem::path root_;
  std::filesystem::path pcd_;
  std::filesystem::path truth_;
};

void expectTruthContractFailure(const FrameSpec& spec) {
  try {
    (void)PcdAdapter().load(spec);
    FAIL() << "an adapter must reject truth/PCD mutation";
  } catch (const AdapterError& error) {
    EXPECT_EQ(error.code(), ErrorCode::TruthContractViolation);
  }
}

// 输入合同必须保留源点身份，不能把长度不一致的数据悄悄交给流水线。
TEST(PipelineContract, FrameInputContract) {
  FrameInput valid = makeFrame({{{0.0F, 0.0F, 0.0F, 1.0F}}});
  EXPECT_TRUE(validateFrameInput(valid).ok());

  valid.source_point_ids.clear();
  const ErrorStatus invalid = validateFrameInput(valid);
  EXPECT_FALSE(invalid.ok());
  EXPECT_EQ(invalid.code, ErrorCode::FrameContractViolation);

  FrameInput identities = makeFrame({{{0.0F, 0.0F, 0.0F, 1.0F}},
                                     {{1.0F, 0.0F, 0.0F, 1.0F}}});
  identities.source_point_ids = {9, 3};
  EXPECT_TRUE(validateFrameInput(identities).ok());
  identities.source_point_ids = {9, 9};
  EXPECT_EQ(validateFrameInput(identities).code,
            ErrorCode::FrameContractViolation);
}

// SemanticKITTI 适配器必须按 little-endian 字节合同拆分浮点点记录和
// 32 位标签；该 fixture 仅验证解码/映射，不代表真实数据性能。
TEST(SemanticKittiAdapterContract, DecodesTinyBinaryFixture) {
  const std::filesystem::path root = semantickittiFixtureRoot();
  const auto points = root / "sequences/00/velodyne/000000.bin";
  const auto labels = root / "sequences/00/labels/000000.label";
  FrameSpec spec{points, labels,
                 {"semantickitti-fixture-v1", "00/000000",
                  identity::combinedSourceSha256(points, labels)},
                 {TruthAvailability::Required, TruthAvailability::Partial}};
  spec.point_cloud_sha256 = identity::sha256File(points);
  spec.truth_sha256 = identity::sha256File(labels);
  spec.adapter = "semantickitti";
  spec.data_root = root;
  spec.ground_labels = {40};
  spec.obstacle_labels = {1};
  spec.ignore_labels = {0};
  const FrameInput frame = SemanticKittiAdapter().load(spec);
  ASSERT_EQ(frame.cloud->size(), 2U);
  EXPECT_FLOAT_EQ(frame.cloud->at(0).x, 1.0F);
  EXPECT_FLOAT_EQ(frame.cloud->at(0).intensity, 0.5F);
  ASSERT_TRUE(frame.semantic_labels.has_value());
  ASSERT_TRUE(frame.instance_ids.has_value());
  EXPECT_EQ(frame.semantic_labels->at(0), SemanticLabel::Ground);
  EXPECT_EQ(frame.semantic_labels->at(1), SemanticLabel::Obstacle);
  EXPECT_EQ(frame.instance_ids->at(0), 0U);
  EXPECT_EQ(frame.instance_ids->at(1), 7U);
}

TEST(SemanticKittiAdapterContract, RejectsWrongRootIdentityAndLabelLength) {
  const std::filesystem::path fixture = semantickittiFixtureRoot();
  const std::filesystem::path root =
      std::filesystem::temp_directory_path() / "pcl-semantickitti-fixture";
  std::filesystem::remove_all(root);
  std::filesystem::copy(fixture, root,
                        std::filesystem::copy_options::recursive);
  const auto points = root / "sequences/00/velodyne/000000.bin";
  const auto labels = root / "sequences/00/labels/000000.label";
  FrameSpec spec{points, labels,
                 {"semantickitti-fixture-v1", "00/000000",
                  identity::combinedSourceSha256(points, labels)},
                 {TruthAvailability::Required, TruthAvailability::Partial}};
  spec.point_cloud_sha256 = identity::sha256File(points);
  spec.truth_sha256 = identity::sha256File(labels);
  spec.adapter = "semantickitti";
  spec.ground_labels = {40};
  spec.obstacle_labels = {1};
  spec.ignore_labels = {0};
  EXPECT_THROW(SemanticKittiAdapter().load(spec), AdapterError);
  spec.data_root = root / "other";
  EXPECT_THROW(SemanticKittiAdapter().load(spec), AdapterError);
  spec.data_root = root;
  spec.metadata.frame_id = "00/other";
  EXPECT_THROW(SemanticKittiAdapter().load(spec), AdapterError);
  spec.metadata.frame_id = "00/000000";
  spec.point_cloud_sha256 = std::string(64, '0');
  EXPECT_THROW(SemanticKittiAdapter().load(spec), AdapterError);
  spec.point_cloud_sha256 = identity::sha256File(points);
  std::ofstream labels_out(labels, std::ios::binary | std::ios::app);
  labels_out.put('\0');
  labels_out.close();
  spec.metadata.source_sha256 = identity::combinedSourceSha256(points, labels);
  EXPECT_THROW(SemanticKittiAdapter().load(spec), AdapterError);
  std::filesystem::remove_all(root);
}

// 每个经过清理和 ROI 的源点都必须映射到 PCL 实际输出质心。
TEST(PipelineContract, VoxelProvenanceMapsEveryRetainedSource) {
  FrameInput frame = makeFrame({{{0.01F, 0.01F, 0.01F, 1.0F}},
                                {{0.02F, 0.02F, 0.02F, 2.0F}},
                                {{1.01F, 1.01F, 1.01F, 3.0F}}});
  pcl::VoxelGrid<pcl::PointXYZI> voxel_grid;
  voxel_grid.setInputCloud(frame.cloud);
  voxel_grid.setLeafSize(0.2F, 0.2F, 0.2F);
  voxel_grid.setSaveLeafLayout(true);
  pcl::PointCloud<pcl::PointXYZI> output;
  voxel_grid.filter(output);

  const ProvenanceResult result =
      buildVoxelProvenance(*frame.cloud, frame.source_point_ids, voxel_grid,
                           output.size());
  ASSERT_TRUE(result.status.ok()) << result.status.message;
  std::vector<std::uint64_t> contributors;
  for (const VoxelRecord& voxel : result.voxels) {
    contributors.insert(contributors.end(), voxel.contributors.begin(),
                        voxel.contributors.end());
  }
  std::sort(contributors.begin(), contributors.end());
  EXPECT_EQ(contributors, frame.source_point_ids);
  EXPECT_EQ(result.voxels.size(), output.size());
}

// 重复坐标仍是两个不同源点身份，但它们必须进入同一个权威体素。
TEST(PipelineContract, VoxelProvenanceHandlesDuplicates) {
  FrameInput frame = makeFrame({{{0.1F, 0.1F, 0.1F, 1.0F}},
                                {{0.1F, 0.1F, 0.1F, 1.0F}}});
  frame.source_point_ids = {41, 42};
  pcl::VoxelGrid<pcl::PointXYZI> voxel_grid;
  voxel_grid.setInputCloud(frame.cloud);
  voxel_grid.setLeafSize(0.2F, 0.2F, 0.2F);
  voxel_grid.setSaveLeafLayout(true);
  pcl::PointCloud<pcl::PointXYZI> output;
  voxel_grid.filter(output);

  const ProvenanceResult result =
      buildVoxelProvenance(*frame.cloud, frame.source_point_ids, voxel_grid,
                           output.size());
  ASSERT_TRUE(result.status.ok()) << result.status.message;
  ASSERT_EQ(result.voxels.size(), 1U);
  EXPECT_EQ(result.voxels.front().contributors,
            (std::vector<std::uint64_t>{41, 42}));
}

TEST(PipelineContract, PipelineRejectsEmptyInput) {
  const FrameResult result = LidarPipeline().run(makeFrame({}), testConfig(),
                                                  TimingMode::Correctness);
  EXPECT_EQ(result.status.code, ErrorCode::EmptyInput);
  EXPECT_EQ(result.status.state, ResultState::Error);
}

TEST(PipelineContract, PipelineRejectsUnrepresentableClusterSize) {
  PipelineConfig config = testConfig();
  config.cluster_min_size = std::numeric_limits<std::size_t>::max();
  config.cluster_max_size = std::numeric_limits<std::size_t>::max();
  const FrameResult result = LidarPipeline().run(
      makePipelineFrame(), config, TimingMode::Correctness);
  EXPECT_EQ(result.status.code, ErrorCode::InvalidArgument);
}

TEST(PipelineContract, AdapterPreservesStructuredErrorCode) {
  FrameSpec spec;
  spec.point_cloud_path = "/path/that/does/not/exist.pcd";
  spec.truth_path = "/path/that/does/not/exist.truth.json";
  spec.metadata = {"test-dataset", "frame-missing", std::string(64, 'c')};
  spec.truth = {TruthAvailability::Required, TruthAvailability::Required};

  try {
    (void)PcdAdapter().load(spec);
    FAIL() << "a missing input must produce a structured adapter error";
  } catch (const AdapterError& error) {
    EXPECT_EQ(error.code(), ErrorCode::IoError);
    EXPECT_NE(std::string(error.what()).find("does not exist"), std::string::npos);
  }
}

TEST(PipelineContract, SyntheticTruthSchemaIsStrictAndMirrored) {
  {
    SyntheticAdapterFixture fixture;
    boost::json::object truth = fixture.readTruth();
    truth["unknown"] = 1;
    fixture.writeTruth(truth);
    expectTruthContractFailure(fixture.spec());
  }
  {
    SyntheticAdapterFixture fixture;
    boost::json::object truth = fixture.readTruth();
    truth.erase("points");
    fixture.writeTruth(truth);
    expectTruthContractFailure(fixture.spec());
  }
  {
    SyntheticAdapterFixture fixture;
    boost::json::object truth = fixture.readTruth();
    truth["ground_label"].as_array().at(0) = "1";
    fixture.writeTruth(truth);
    expectTruthContractFailure(fixture.spec());
  }
  {
    SyntheticAdapterFixture fixture;
    boost::json::object truth = fixture.readTruth();
    truth["points"].as_array().at(0).as_object()["ground_label"] = 0;
    fixture.writeTruth(truth);
    expectTruthContractFailure(fixture.spec());
  }
  {
    SyntheticAdapterFixture fixture;
    boost::json::object truth = fixture.readTruth();
    truth["profile"] = "stress";
    fixture.writeTruth(truth);
    expectTruthContractFailure(fixture.spec());
  }
}

TEST(PipelineContract, AdapterChecksAllFourFiniteFieldsBothWays) {
  for (float value : {std::numeric_limits<float>::quiet_NaN(),
                      std::numeric_limits<float>::infinity()}) {
    SyntheticAdapterFixture fixture;
    fixture.setFirstIntensity(value);
    expectTruthContractFailure(fixture.spec());
  }

  SyntheticAdapterFixture fixture;
  boost::json::object truth = fixture.readTruth();
  truth["finite"].as_array().at(0) = false;
  boost::json::object& point =
      truth["points"].as_array().at(0).as_object();
  point["finite"] = false;
  point["ground_label"] = -1;
  point["instance_id"] = 0;
  point["scene_family"] = "nonfinite";
  point["nonfinite_reason"] = "declared_only";
  truth["ground_label"].as_array().at(0) = -1;
  truth["instance_id"].as_array().at(0) = 0;
  fixture.writeTruth(truth);
  expectTruthContractFailure(fixture.spec());
}

TEST(PipelineContract, CleanupAndRoiSourceIdentitiesAreDistinct) {
  FrameInput frame = makePipelineFrame();
  const std::uint64_t outside_id = frame.source_point_ids.size();
  pcl::PointXYZI outside;
  outside.x = 100.0F;
  outside.y = 0.0F;
  outside.z = 0.0F;
  outside.intensity = 1.0F;
  frame.cloud->push_back(outside);
  frame.source_point_ids.push_back(outside_id);

  const std::uint64_t nonfinite_id = frame.source_point_ids.size();
  pcl::PointXYZI nonfinite;
  nonfinite.x = 0.0F;
  nonfinite.y = 0.0F;
  nonfinite.z = 0.0F;
  nonfinite.intensity = std::numeric_limits<float>::quiet_NaN();
  frame.cloud->push_back(nonfinite);
  frame.source_point_ids.push_back(nonfinite_id);

  const FrameResult result =
      LidarPipeline().run(frame, testConfig(), TimingMode::Correctness);
  ASSERT_TRUE(result.status.ok()) << result.status.message;
  EXPECT_NE(std::find(result.cleaned_source_point_ids.begin(),
                      result.cleaned_source_point_ids.end(), outside_id),
            result.cleaned_source_point_ids.end());
  EXPECT_EQ(std::find(result.cleaned_source_point_ids.begin(),
                      result.cleaned_source_point_ids.end(), nonfinite_id),
            result.cleaned_source_point_ids.end());
  EXPECT_EQ(std::find(result.roi_source_point_ids.begin(),
                      result.roi_source_point_ids.end(), outside_id),
            result.roi_source_point_ids.end());
}

// 两次运行都新建 SACSegmentation(false)，从而固定使用 PCL seed 12345。
TEST(PipelineContract, PipelineUsesPclFixedSeed) {
  const FrameInput frame = makePipelineFrame();
  const FrameResult first =
      LidarPipeline().run(frame, testConfig(), TimingMode::Correctness);
  const FrameResult second =
      LidarPipeline().run(frame, testConfig(), TimingMode::Correctness);
  ASSERT_TRUE(first.status.ok()) << first.status.message;
  ASSERT_TRUE(second.status.ok()) << second.status.message;
  EXPECT_EQ(first.sac_seed, 12345U);
  EXPECT_EQ(second.sac_seed, 12345U);
  EXPECT_EQ(first.ground_mask, second.ground_mask);
  EXPECT_EQ(first.plane_coefficients, second.plane_coefficients);
}

TEST(PipelineContract, ClustersHaveStableOrder) {
  const FrameInput frame = makePipelineFrame();
  const FrameResult first =
      LidarPipeline().run(frame, testConfig(), TimingMode::Correctness);
  const FrameResult second =
      LidarPipeline().run(frame, testConfig(), TimingMode::Correctness);
  ASSERT_TRUE(first.status.ok()) << first.status.message;
  ASSERT_TRUE(second.status.ok()) << second.status.message;
  ASSERT_GE(first.clusters.size(), 2U);
  EXPECT_EQ(first.clusters, second.clusters);
  EXPECT_TRUE(std::is_sorted(first.clusters.begin(), first.clusters.end(),
                             StableClusterLess{}));
}

// 主体序列化不含 full_e2e_ms；外层封装最后加入该字段，避免计时自引用。
TEST(PipelineContract, JsonlHasTimingBoundaries) {
  FrameResult result;
  result.status = ErrorStatus::success();
  result.metadata = {"test-dataset", "frame-0000", std::string(64, 'b')};
  result.sac_seed = 12345;
  result.cleaned_source_point_ids = {1, 2};
  result.roi_source_point_ids = {1};
  result.voxel_provenance = {{{0, 0, 0}, 0, {1}}};
  result.ground_mask = {{{0, 0, 0}, false}};
  result.clusters = {{{{0, 0, 0}}, {1.0, 2.0, 3.0}}};
  result.timings.compute_only_ms = 1.25;
  result.timing_mode = TimingMode::Correctness;
  const std::string body = serializeResultBody(result);
  EXPECT_EQ(body.find("full_e2e_ms"), std::string::npos);
  EXPECT_NE(body.find("\"timing_mode\":\"correctness\""),
            std::string::npos);
  EXPECT_NE(body.find("\"compute_only_ms\":1.250000"), std::string::npos);
  EXPECT_NE(body.find("\"cleaned_source_point_ids\""), std::string::npos);
  EXPECT_NE(body.find("\"roi_source_point_ids\""), std::string::npos);
  EXPECT_NE(body.find("\"voxel_provenance\""), std::string::npos);
  EXPECT_NE(body.find("\"ground_mask\""), std::string::npos);
  EXPECT_NE(body.find("\"members\""), std::string::npos);

  result.timing_mode = TimingMode::Performance;
  const std::string performance_body = serializeResultBody(result);
  EXPECT_NE(performance_body.find("\"timing_mode\":\"performance\""),
            std::string::npos);
  EXPECT_EQ(performance_body.find("source_point_ids"), std::string::npos);
  EXPECT_EQ(performance_body.find("\"voxel_provenance\""), std::string::npos);
  EXPECT_EQ(performance_body.find("\"ground_mask\""), std::string::npos);
  EXPECT_EQ(performance_body.find("\"members\""), std::string::npos);
  EXPECT_NE(performance_body.find("\"member_count\":1"), std::string::npos);
  const std::string line = wrapTimedJsonl(body, 1.75);
  EXPECT_EQ(line.back(), '\n');
  EXPECT_NE(line.find("\"full_e2e_ms\":1.750000"), std::string::npos);
  EXPECT_EQ(std::count(line.begin(), line.end(), '\n'), 1);

  const std::string error_line = serializeErrorJsonl(
      ErrorCode::SerializationFailure, "quote=\" newline=\n backslash=\\");
  EXPECT_NE(error_line.find("quote=\\\" newline=\\n backslash=\\\\"),
            std::string::npos);
  EXPECT_EQ(std::count(error_line.begin(), error_line.end(), '\n'), 1);
}

FrameResult makeTruthResult() {
  FrameResult result;
  result.status = ErrorStatus::success();
  result.metadata = {"test-dataset", "frame-0000", std::string(64, 'a')};
  result.cleaned_source_point_ids = {101, 202, 303, 404};
  result.roi_source_point_ids = result.cleaned_source_point_ids;
  result.voxel_provenance = {
      {{0, 0, 0}, 0, {101}}, {{1, 0, 0}, 1, {202}},
      {{2, 0, 0}, 2, {303}}, {{3, 0, 0}, 3, {404}}};
  result.ground_mask = {{{0, 0, 0}, true}, {{1, 0, 0}, true},
                        {{2, 0, 0}, false}, {{3, 0, 0}, false}};
  result.clusters = {{{{2, 0, 0}, {3, 0, 0}}, {2.5, 0.0, 1.0}}};
  return result;
}

FrameInput makeTruthFrame(TruthAvailability semantic,
                          TruthAvailability instance) {
  FrameInput frame = makeFrame({{{0.0F, 0.0F, 0.0F, 1.0F}},
                                {{1.0F, 0.0F, 0.0F, 1.0F}},
                                {{2.0F, 0.0F, 1.0F, 1.0F}},
                                {{3.0F, 0.0F, 1.0F, 1.0F}}});
  frame.source_point_ids = {101, 202, 303, 404};
  frame.truth = {semantic, instance};
  frame.semantic_labels = std::vector<SemanticLabel>{
      SemanticLabel::Ground, SemanticLabel::Ground,
      SemanticLabel::Obstacle, SemanticLabel::Obstacle};
  frame.instance_ids = std::vector<std::uint32_t>{0, 0, 7, 7};
  return frame;
}

// required 能力缺失必须成为结构化失败，不能伪造零分。
TEST(TruthCapabilityContract, RequiredMissingFails) {
  FrameInput frame = makeTruthFrame(TruthAvailability::Required,
                                    TruthAvailability::Required);
  frame.semantic_labels.reset();
  const QualityReport report = evaluateTruth(makeTruthResult(), frame);
  EXPECT_EQ(report.status, QualityStatus::Failed);
  EXPECT_TRUE(report.required_failure);
  EXPECT_FALSE(report.errors.empty());
}

TEST(TruthCapabilityContract, OptionalMissingIsNotAvailable) {
  FrameInput frame = makeTruthFrame(TruthAvailability::Optional,
                                    TruthAvailability::Optional);
  frame.semantic_labels.reset();
  frame.instance_ids.reset();
  const QualityReport report = evaluateTruth(makeTruthResult(), frame);
  EXPECT_EQ(report.status, QualityStatus::NotAvailable);
  EXPECT_FALSE(report.required_failure);
  EXPECT_EQ(report.semantic.status, MetricStatus::NotAvailable);
  EXPECT_EQ(report.instance.status, MetricStatus::NotAvailable);
}

TEST(TruthCapabilityContract, RequiredInstanceNeedsSemanticMapping) {
  FrameInput frame = makeTruthFrame(TruthAvailability::Optional,
                                    TruthAvailability::Required);
  frame.semantic_labels.reset();
  const QualityReport report = evaluateTruth(makeTruthResult(), frame);
  EXPECT_EQ(report.status, QualityStatus::Failed);
  EXPECT_TRUE(report.required_failure);
}

TEST(TruthCapabilityContract, PartialReportsCoverageAndProjectedMetrics) {
  FrameInput frame = makeTruthFrame(TruthAvailability::Partial,
                                    TruthAvailability::Partial);
  frame.semantic_labels = std::vector<SemanticLabel>{
      SemanticLabel::Ground, SemanticLabel::Ignore,
      SemanticLabel::Obstacle, SemanticLabel::Ignore};
  frame.instance_ids = std::vector<std::uint32_t>{0, 0, 7, 0};
  const QualityReport report = evaluateTruth(makeTruthResult(), frame);
  ASSERT_EQ(report.status, QualityStatus::Passed);
  EXPECT_EQ(report.semantic.labeled_numerator, 2U);
  EXPECT_EQ(report.semantic.eligible_denominator, 2U);
  EXPECT_DOUBLE_EQ(report.semantic.coverage.value(), 1.0);
  EXPECT_DOUBLE_EQ(report.semantic.ground.f1.value(), 1.0);
  EXPECT_EQ(report.instance.labeled_numerator, 1U);
  EXPECT_EQ(report.instance.truth_instance_count, 1U);
  EXPECT_DOUBLE_EQ(report.instance.matching_rate.value(), 1.0);
}

TEST(TruthCapabilityContract, AbsentForbidsNumericMetrics) {
  FrameInput frame = makeTruthFrame(TruthAvailability::Absent,
                                    TruthAvailability::Absent);
  const QualityReport report = evaluateTruth(makeTruthResult(), frame);
  EXPECT_EQ(report.status, QualityStatus::NotAvailable);
  EXPECT_FALSE(report.semantic.coverage.has_value());
  EXPECT_FALSE(report.semantic.ground.f1.has_value());
  EXPECT_FALSE(report.instance.matching_rate.has_value());
  EXPECT_TRUE(report.voxel_truth.empty());

  FrameResult result = makeTruthResult();
  result.quality = report;
  const boost::json::object serialized =
      boost::json::parse(serializeResultBody(result)).as_object();
  const boost::json::object& quality = serialized.at("quality").as_object();
  const boost::json::object& semantic = quality.at("semantic").as_object();
  for (const char* field : {"labeled_numerator", "eligible_denominator",
                            "coverage"}) {
    EXPECT_TRUE(semantic.at(field).is_null()) << field;
  }
  for (const char* category : {"ground", "obstacle"}) {
    const boost::json::object& metrics = semantic.at(category).as_object();
    for (const char* field : {"tp", "fp", "fn", "precision", "recall", "f1"}) {
      EXPECT_TRUE(metrics.at(field).is_null()) << category << '.' << field;
    }
  }
  const boost::json::object& instance = quality.at("instance").as_object();
  for (const char* field : {"labeled_numerator", "eligible_denominator",
                            "coverage", "truth_instance_count",
                            "predicted_instance_count", "matched_instance_count",
                            "matching_rate", "false_merges", "false_splits",
                            "matched_centroid_error_m",
                            "matched_size_error_points"}) {
    EXPECT_TRUE(instance.at(field).is_null()) << field;
  }
  for (const boost::json::value& voxel_value :
       serialized.at("voxel_provenance").as_array()) {
    const boost::json::object& voxel = voxel_value.as_object();
    EXPECT_TRUE(voxel.at("truth_semantic").is_null());
    EXPECT_TRUE(voxel.at("truth_instance_ids").is_null());
  }
}

TEST(TruthCapabilityContract, ProjectionUsesSourceIdsNotVectorIndices) {
  const QualityReport report = evaluateTruth(
      makeTruthResult(), makeTruthFrame(TruthAvailability::Required,
                                        TruthAvailability::Required));
  ASSERT_EQ(report.status, QualityStatus::Passed);
  EXPECT_DOUBLE_EQ(report.semantic.ground.precision.value(), 1.0);
  EXPECT_DOUBLE_EQ(report.semantic.obstacle.recall.value(), 1.0);
  EXPECT_EQ(report.instance.matched_instance_count, 1U);
  EXPECT_EQ(report.instance.false_merges, 0U);
  EXPECT_EQ(report.instance.false_splits, 0U);
}

TEST(TruthCapabilityContract, ZeroDenominatorIsExplicitlyUnavailable) {
  FrameInput frame = makeTruthFrame(TruthAvailability::Partial,
                                    TruthAvailability::Partial);
  frame.semantic_labels = std::vector<SemanticLabel>(4, SemanticLabel::Ignore);
  frame.instance_ids = std::vector<std::uint32_t>(4, 0);
  const QualityReport report = evaluateTruth(makeTruthResult(), frame);
  EXPECT_EQ(report.semantic.status, MetricStatus::NotAvailable);
  EXPECT_TRUE(report.semantic.truth_present);
  EXPECT_FALSE(report.semantic.ground.precision.has_value());
  EXPECT_EQ(report.instance.status, MetricStatus::NotAvailable);
  EXPECT_TRUE(report.instance.truth_present);
}

TEST(TruthCapabilityContract, PresenceSurvivesSerializationForEmptySubsets) {
  std::ofstream contract("build/quality-presence-contract.jsonl",
                         std::ios::binary | std::ios::trunc);
  ASSERT_TRUE(contract.good());

  auto write = [&contract](FrameResult result, FrameInput frame,
                           const std::string& frame_id) {
    result.metadata.frame_id = frame_id;
    frame.metadata.frame_id = frame_id;
    result.input_point_count = 4;
    result.cleaned_point_count = 4;
    result.roi_point_count = 4;
    result.voxel_point_count = 4;
    result.ground_point_count = 2;
    result.obstacle_point_count = 2;
    result.plane_coefficients = {0.0, 0.0, 1.0, 0.0};
    result.quality = evaluateTruth(result, frame);
    contract << wrapTimedJsonl(serializeResultBody(result), 0.0, 0.0);
    return result.quality;
  };

  FrameInput all_ignore = makeTruthFrame(TruthAvailability::Partial,
                                         TruthAvailability::Optional);
  all_ignore.semantic_labels =
      std::vector<SemanticLabel>(4, SemanticLabel::Ignore);
  all_ignore.instance_ids.reset();
  const QualityReport ignore_report =
      write(makeTruthResult(), all_ignore, "presence-all-ignore");
  EXPECT_TRUE(ignore_report.semantic.truth_present);
  EXPECT_FALSE(ignore_report.instance.truth_present);

  FrameInput no_instances = makeTruthFrame(TruthAvailability::Required,
                                           TruthAvailability::Partial);
  no_instances.instance_ids = std::vector<std::uint32_t>(4, 0);
  const QualityReport instance_report =
      write(makeTruthResult(), no_instances, "presence-no-instances");
  EXPECT_EQ(instance_report.semantic.status, MetricStatus::Available);
  EXPECT_TRUE(instance_report.instance.truth_present);
  EXPECT_EQ(instance_report.instance.status, MetricStatus::NotAvailable);

  FrameInput missing = makeTruthFrame(TruthAvailability::Optional,
                                      TruthAvailability::Optional);
  missing.semantic_labels.reset();
  missing.instance_ids.reset();
  const QualityReport missing_report =
      write(makeTruthResult(), missing, "presence-missing");
  EXPECT_FALSE(missing_report.semantic.truth_present);
  EXPECT_FALSE(missing_report.instance.truth_present);
}

TEST(TruthCapabilityContract, InvalidProvenanceOrMaskFails) {
  FrameResult result = makeTruthResult();
  result.voxel_provenance.front().contributors = {999};
  QualityReport report = evaluateTruth(
      result, makeTruthFrame(TruthAvailability::Required,
                             TruthAvailability::Required));
  EXPECT_EQ(report.status, QualityStatus::Failed);
  EXPECT_FALSE(report.errors.empty());

  result = makeTruthResult();
  result.ground_mask.pop_back();
  report = evaluateTruth(result, makeTruthFrame(TruthAvailability::Required,
                                                TruthAvailability::Required));
  EXPECT_EQ(report.status, QualityStatus::Failed);
}

TEST(TruthCapabilityContract, ProvenanceExactlyCoversUniqueRoiSources) {
  const FrameInput frame = makeTruthFrame(TruthAvailability::Required,
                                          TruthAvailability::Required);
  FrameResult missing = makeTruthResult();
  missing.voxel_provenance.pop_back();
  missing.ground_mask.pop_back();
  missing.clusters.front().members.pop_back();
  EXPECT_EQ(evaluateTruth(missing, frame).status, QualityStatus::Failed);

  FrameResult extra = makeTruthResult();
  extra.roi_source_point_ids.pop_back();
  EXPECT_EQ(evaluateTruth(extra, frame).status, QualityStatus::Failed);

  FrameResult duplicate = makeTruthResult();
  duplicate.roi_source_point_ids.back() = duplicate.roi_source_point_ids.front();
  EXPECT_EQ(evaluateTruth(duplicate, frame).status, QualityStatus::Failed);
}

TEST(TruthCapabilityContract, ValidZeroF1IsNotUnavailable) {
  FrameInput frame = makeTruthFrame(TruthAvailability::Required,
                                    TruthAvailability::Absent);
  FrameResult inverse = makeTruthResult();
  for (GroundMaskRecord& item : inverse.ground_mask) item.ground = !item.ground;
  inverse.clusters.clear();
  const QualityReport both = evaluateTruth(inverse, frame);
  ASSERT_EQ(both.semantic.status, MetricStatus::Available);
  ASSERT_TRUE(both.semantic.ground.f1.has_value());
  EXPECT_DOUBLE_EQ(*both.semantic.ground.f1, 0.0);

  frame.semantic_labels = std::vector<SemanticLabel>(4, SemanticLabel::Obstacle);
  FrameResult only_fp = makeTruthResult();
  only_fp.clusters.clear();
  const QualityReport fp = evaluateTruth(only_fp, frame);
  ASSERT_TRUE(fp.semantic.ground.f1.has_value());
  EXPECT_DOUBLE_EQ(*fp.semantic.ground.f1, 0.0);

  frame.semantic_labels = std::vector<SemanticLabel>(4, SemanticLabel::Ground);
  FrameResult only_fn = makeTruthResult();
  for (GroundMaskRecord& item : only_fn.ground_mask) item.ground = false;
  const QualityReport fn = evaluateTruth(only_fn, frame);
  ASSERT_TRUE(fn.semantic.ground.f1.has_value());
  EXPECT_DOUBLE_EQ(*fn.semantic.ground.f1, 0.0);

  frame.semantic_labels = std::vector<SemanticLabel>(4, SemanticLabel::Obstacle);
  const QualityReport zero = evaluateTruth(only_fn, frame);
  EXPECT_FALSE(zero.semantic.ground.f1.has_value());
}

TEST(TruthCapabilityContract, InstanceReportsMergeSplitCentroidAndSize) {
  FrameInput split_frame = makeTruthFrame(TruthAvailability::Required,
                                          TruthAvailability::Required);
  FrameResult split = makeTruthResult();
  split.clusters = {{{{2, 0, 0}}, {2.0, 0.0, 1.0}},
                    {{{3, 0, 0}}, {3.0, 0.0, 1.0}}};
  const QualityReport split_report = evaluateTruth(split, split_frame);
  EXPECT_EQ(split_report.instance.false_splits, 1U);
  ASSERT_TRUE(split_report.instance.matched_centroid_error_m.has_value());
  EXPECT_GT(*split_report.instance.matched_centroid_error_m, 0.0);
  ASSERT_TRUE(split_report.instance.matched_size_error_points.has_value());
  EXPECT_DOUBLE_EQ(*split_report.instance.matched_size_error_points, 1.0);

  FrameInput merge_frame = split_frame;
  merge_frame.instance_ids = std::vector<std::uint32_t>{0, 0, 7, 8};
  const QualityReport merge_report = evaluateTruth(makeTruthResult(), merge_frame);
  EXPECT_EQ(merge_report.instance.false_merges, 1U);
  EXPECT_EQ(merge_report.instance.truth_instance_count, 2U);
  EXPECT_EQ(merge_report.instance.predicted_instance_count, 1U);
}

}  // namespace
}  // namespace lidar_ground_cluster
