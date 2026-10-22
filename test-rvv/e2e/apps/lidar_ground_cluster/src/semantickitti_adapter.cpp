#include "lidar_ground_cluster/adapters.h"

#include <array>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <limits>
#include <sstream>

#include "impl/canonical_identity.hpp"

namespace lidar_ground_cluster {
namespace {

[[noreturn]] void fail(ErrorCode code, const std::string& message) {
  throw AdapterError(code, message);
}

std::uint32_t u32(const unsigned char* bytes) {
  return static_cast<std::uint32_t>(bytes[0]) |
         (static_cast<std::uint32_t>(bytes[1]) << 8U) |
         (static_cast<std::uint32_t>(bytes[2]) << 16U) |
         (static_cast<std::uint32_t>(bytes[3]) << 24U);
}

float f32(const unsigned char* bytes) {
  const std::uint32_t bits = u32(bytes);
  float result = 0.0F;
  std::memcpy(&result, &bits, sizeof(result));
  return result;
}

bool contains(const std::vector<std::uint16_t>& values, std::uint16_t needle) {
  for (const auto value : values) {
    if (value == needle) return true;
  }
  return false;
}

bool underRoot(const std::filesystem::path& root,
               const std::filesystem::path& child) {
  if (root.empty() || !std::filesystem::is_directory(root)) return false;
  const auto relative = std::filesystem::relative(
      std::filesystem::weakly_canonical(child),
      std::filesystem::weakly_canonical(root));
  return !relative.empty() && relative != "." &&
         *relative.begin() != "..";
}

}  // namespace

FrameInput SemanticKittiAdapter::load(const FrameSpec& spec) const {
  if (spec.adapter != "semantickitti") {
    fail(ErrorCode::InvalidArgument, "invalid SemanticKITTI adapter identity");
  }
  if (spec.truth.semantic != TruthAvailability::Required ||
      spec.truth.instance != TruthAvailability::Partial) {
    fail(ErrorCode::TruthContractViolation,
         "SemanticKITTI truth must be required/partial");
  }
  if (spec.metadata.dataset_id.empty() || spec.metadata.frame_id.empty() ||
      spec.metadata.source_sha256.size() != 64) {
    fail(ErrorCode::FrameIdentityMismatch, "invalid SemanticKITTI frame identity field");
  }
  if (spec.data_root.empty() || !std::filesystem::is_directory(spec.data_root)) {
    fail(ErrorCode::IoError, "SemanticKITTI data root is empty, does not exist, or is not a directory");
  }
  if (!underRoot(spec.data_root, spec.point_cloud_path) ||
      !underRoot(spec.data_root, spec.truth_path)) {
    fail(ErrorCode::IoError, "input path is outside the configured data root");
  }
  if (spec.ground_labels.empty() || spec.obstacle_labels.empty()) {
    fail(ErrorCode::InvalidArgument, "SemanticKITTI ground/obstacle mapping is empty");
  }
  for (const auto label : spec.ground_labels) {
    if (contains(spec.obstacle_labels, label) || contains(spec.ignore_labels, label))
      fail(ErrorCode::InvalidArgument, "SemanticKITTI label mappings must be mutually exclusive");
  }
  for (const auto label : spec.obstacle_labels) {
    if (contains(spec.ignore_labels, label))
      fail(ErrorCode::InvalidArgument, "SemanticKITTI label mappings must be mutually exclusive");
  }
  if (!std::filesystem::is_regular_file(spec.point_cloud_path) ||
      !std::filesystem::is_regular_file(spec.truth_path)) {
    fail(ErrorCode::IoError, "SemanticKITTI .bin/.label file does not exist");
  }
  if (spec.point_cloud_sha256.size() != 64 ||
      spec.truth_sha256.size() != 64 ||
      identity::sha256File(spec.point_cloud_path) != spec.point_cloud_sha256 ||
      identity::sha256File(spec.truth_path) != spec.truth_sha256) {
    fail(ErrorCode::SourceHashMismatch,
         "SemanticKITTI .bin/.label configured SHA-256 mismatch");
  }
  const auto point_sequence = spec.point_cloud_path.parent_path().parent_path().filename();
  const auto label_sequence = spec.truth_path.parent_path().parent_path().filename();
  if (point_sequence != label_sequence ||
      spec.point_cloud_path.stem() != spec.truth_path.stem() ||
      spec.metadata.frame_id !=
          (point_sequence.string() + "/" + spec.point_cloud_path.stem().string())) {
    fail(ErrorCode::FrameIdentityMismatch,
         "SemanticKITTI sequence/frame is inconsistent with FrameSpec identity");
  }
  if (identity::combinedSourceSha256(spec.point_cloud_path, spec.truth_path) !=
      spec.metadata.source_sha256) {
    fail(ErrorCode::SourceHashMismatch, "SemanticKITTI combined SHA-256 mismatch");
  }

  const auto bin_size = std::filesystem::file_size(spec.point_cloud_path);
  const auto label_size = std::filesystem::file_size(spec.truth_path);
  if (bin_size % 16U != 0U || label_size % 4U != 0U ||
      bin_size / 16U != label_size / 4U) {
    fail(ErrorCode::PcdContractViolation,
         ".bin/.label byte length or point label count is inconsistent");
  }
  const std::size_t count = static_cast<std::size_t>(bin_size / 16U);
  std::ifstream points(spec.point_cloud_path, std::ios::binary);
  std::ifstream labels(spec.truth_path, std::ios::binary);
  if (!points || !labels) fail(ErrorCode::IoError, "cannot open SemanticKITTI input");

  FrameInput input;
  input.metadata = spec.metadata;
  input.truth = spec.truth;
  input.semantic_labels.emplace();
  input.instance_ids.emplace();
  input.cloud->reserve(count);
  input.source_point_ids.reserve(count);
  input.semantic_labels->reserve(count);
  input.instance_ids->reserve(count);
  for (std::size_t index = 0; index < count; ++index) {
    std::array<unsigned char, 16> pbytes{};
    std::array<unsigned char, 4> lbytes{};
    points.read(reinterpret_cast<char*>(pbytes.data()), pbytes.size());
    labels.read(reinterpret_cast<char*>(lbytes.data()), lbytes.size());
    if (!points || !labels) fail(ErrorCode::PcdContractViolation, "input file ends early");
    pcl::PointXYZI point{f32(pbytes.data()), f32(pbytes.data() + 4),
                         f32(pbytes.data() + 8), f32(pbytes.data() + 12)};
    if (!isFinitePoint(point)) fail(ErrorCode::PcdContractViolation, "point coordinate or intensity is not finite");
    const std::uint32_t raw = u32(lbytes.data());
    const std::uint16_t semantic = static_cast<std::uint16_t>(raw & 0xffffU);
    const std::uint32_t instance = raw >> 16U;
    SemanticLabel mapped;
    if (contains(spec.ground_labels, semantic)) {
      mapped = SemanticLabel::Ground;
    } else if (contains(spec.obstacle_labels, semantic)) {
      mapped = SemanticLabel::Obstacle;
    } else if (contains(spec.ignore_labels, semantic)) {
      mapped = SemanticLabel::Ignore;
    } else {
      fail(ErrorCode::TruthContractViolation,
           "SemanticKITTI label is not covered by the configured mapping");
    }
    input.cloud->push_back(point);
    input.source_point_ids.push_back(static_cast<std::uint64_t>(index));
    input.semantic_labels->push_back(mapped);
    input.instance_ids->push_back(instance);
  }
  input.cloud->width = static_cast<std::uint32_t>(count);
  input.cloud->height = 1;
  input.cloud->is_dense = true;
  return input;
}

}  // namespace lidar_ground_cluster
