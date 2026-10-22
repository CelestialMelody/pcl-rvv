#include "lidar_ground_cluster/adapters.h"

#include <boost/json.hpp>

#include <array>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <limits>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <unordered_set>
#include <utility>
#include <vector>

#include "impl/canonical_identity.hpp"

namespace lidar_ground_cluster {
namespace {

constexpr const char* kGeneratorVersion = "synthetic-generator-v1";
constexpr std::array<const char*, 10> kSceneFamilies = {
    "horizontal_ground", "sloped_ground", "mild_undulation", "box",
    "cylinder", "vehicle", "sparse_target", "outlier", "duplicate",
    "nonfinite"};

[[noreturn]] void fail(ErrorCode code, const std::string& message) {
  throw AdapterError(code, message);
}

std::pair<std::size_t, std::streampos> readPcdHeader(std::ifstream& stream) {
  static const std::array<std::string, 10> fixed = {
      "VERSION .7", "FIELDS x y z intensity", "SIZE 4 4 4 4",
      "TYPE F F F F", "COUNT 1 1 1 1", "", "HEIGHT 1",
      "VIEWPOINT 0 0 0 1 0 0 0", "", "DATA binary"};
  std::size_t width = 0;
  std::size_t points = 0;
  for (std::size_t index = 0; index < fixed.size(); ++index) {
    std::string line;
    if (!std::getline(stream, line)) {
      fail(ErrorCode::PcdContractViolation, "PCD header has fewer than ten lines");
    }
    if (index == 5) {
      std::istringstream parser(line);
      std::string key;
      if (!(parser >> key >> width) || key != "WIDTH" || width == 0 ||
          parser.peek() != std::char_traits<char>::eof()) {
        fail(ErrorCode::PcdContractViolation, "invalid PCD WIDTH");
      }
    } else if (index == 8) {
      std::istringstream parser(line);
      std::string key;
      if (!(parser >> key >> points) || key != "POINTS" || points == 0 ||
          parser.peek() != std::char_traits<char>::eof()) {
        fail(ErrorCode::PcdContractViolation, "invalid PCD POINTS");
      }
    } else if (line != fixed[index]) {
      fail(ErrorCode::PcdContractViolation,
           "PCD fixed header fields do not match the synthetic-v1 contract");
    }
  }
  if (width != points) {
    fail(ErrorCode::PcdContractViolation, "PCD WIDTH and POINTS are inconsistent");
  }
  return {points, stream.tellg()};
}

float decodeLittleEndianFloat(const unsigned char* bytes) {
  const std::uint32_t bits = static_cast<std::uint32_t>(bytes[0]) |
                             (static_cast<std::uint32_t>(bytes[1]) << 8U) |
                             (static_cast<std::uint32_t>(bytes[2]) << 16U) |
                             (static_cast<std::uint32_t>(bytes[3]) << 24U);
  float value = 0.0F;
  static_assert(sizeof(value) == sizeof(bits),
                "synthetic PCD requires 32-bit float");
  std::memcpy(&value, &bits, sizeof(value));
  return value;
}

void requireExactFields(const boost::json::object& object,
                        const std::set<std::string>& expected,
                        const std::string& context) {
  std::set<std::string> actual;
  for (const auto& entry : object) actual.emplace(entry.key());
  if (actual != expected) {
    fail(ErrorCode::TruthContractViolation,
         context + " field set does not match the schema");
  }
}

std::int64_t requireInteger(const boost::json::value& value,
                            const std::string& context) {
  if (value.is_int64()) return value.as_int64();
  if (value.is_uint64() &&
      value.as_uint64() <=
          static_cast<std::uint64_t>(std::numeric_limits<std::int64_t>::max())) {
    return static_cast<std::int64_t>(value.as_uint64());
  }
  fail(ErrorCode::TruthContractViolation, context + " must be an integer");
}

std::string requireString(const boost::json::value& value,
                          const std::string& context) {
  if (!value.is_string()) {
    fail(ErrorCode::TruthContractViolation, context + " must be a string");
  }
  return std::string(value.as_string());
}

bool requireBool(const boost::json::value& value,
                 const std::string& context) {
  if (!value.is_bool()) {
    fail(ErrorCode::TruthContractViolation, context + " must be a boolean");
  }
  return value.as_bool();
}

bool isSceneFamily(const std::string& value) {
  for (const char* family : kSceneFamilies) {
    if (value == family) return true;
  }
  return false;
}

struct ProfileContract {
  const char* dataset_id;
  std::size_t min_points;
  std::size_t max_points;
};

ProfileContract profileContract(const std::string& profile) {
  if (profile == "smoke") return {"synthetic-v1", 220, 320};
  if (profile == "standard") return {"synthetic-standard", 220, 340};
  if (profile == "stress") return {"synthetic-stress", 220, 360};
  fail(ErrorCode::TruthContractViolation, "invalid truth profile");
}

void validateParameterSummary(const boost::json::value& value) {
  if (!value.is_object()) {
    fail(ErrorCode::TruthContractViolation,
         "truth parameter_summary must be an object");
  }
  const boost::json::object& summary = value.as_object();
  requireExactFields(summary,
                     {"ground_models", "object_instances", "duplicate_source",
                      "nonfinite_policy"},
                     "truth parameter_summary");

  const boost::json::value& ground_models = summary.at("ground_models");
  if (!ground_models.is_array() || ground_models.as_array().size() != 3) {
    fail(ErrorCode::TruthContractViolation,
         "truth ground_models must be three strings");
  }
  static const std::array<const char*, 3> expected_models = {
      "z=0", "z=0.035*x+0.012*y",
      "z=0.06*sin(0.42*x)*cos(0.31*y)"};
  for (std::size_t index = 0; index < expected_models.size(); ++index) {
    if (requireString(ground_models.as_array()[index], "truth ground_models") !=
        expected_models[index]) {
      fail(ErrorCode::TruthContractViolation,
           "truth ground_models do not match the fixed generation parameters");
    }
  }

  const boost::json::value& object_instances = summary.at("object_instances");
  if (!object_instances.is_object()) {
    fail(ErrorCode::TruthContractViolation,
         "truth object_instances must be an object");
  }
  const boost::json::object& instances = object_instances.as_object();
  requireExactFields(instances,
                     {"box", "cylinder", "vehicle", "sparse_target", "outlier"},
                     "truth object_instances");
  static const std::array<const char*, 5> instance_names = {
      "box", "cylinder", "vehicle", "sparse_target", "outlier"};
  for (std::size_t index = 0; index < instance_names.size(); ++index) {
    if (requireInteger(instances.at(instance_names[index]),
                       "truth object_instances") !=
        static_cast<std::int64_t>(index + 1)) {
      fail(ErrorCode::TruthContractViolation,
           "truth object_instances do not match the fixed instance numbering");
    }
  }
  if (requireString(summary.at("duplicate_source"),
                    "truth duplicate_source") != "first_box_point" ||
      requireString(summary.at("nonfinite_policy"),
                    "truth nonfinite_policy") !=
          "ground_label=-1, instance_id=0, finite=false") {
    fail(ErrorCode::TruthContractViolation,
         "truth parameter_summary does not match the fixed generation parameters");
  }
}

boost::json::object readTruth(const std::filesystem::path& path) {
  try {
    std::ifstream stream(path);
    if (!stream) fail(ErrorCode::IoError, "cannot open truth file");
    const std::string text{std::istreambuf_iterator<char>(stream),
                           std::istreambuf_iterator<char>()};
    boost::json::value value = boost::json::parse(text);
    if (!value.is_object()) {
      fail(ErrorCode::TruthContractViolation, "truth JSON top level must be an object");
    }
    return value.as_object();
  } catch (const AdapterError&) {
    throw;
  } catch (const std::exception& error) {
    fail(ErrorCode::TruthContractViolation,
         std::string("cannot parse truth JSON: ") + error.what());
  }
}

}  // namespace

ErrorStatus validateFrameInput(const FrameInput& input) {
  if (!input.cloud) {
    return ErrorStatus::error(ErrorCode::FrameContractViolation,
                              "FrameInput.cloud is empty");
  }
  const std::size_t size = input.cloud->size();
  if (input.source_point_ids.size() != size) {
    return ErrorStatus::error(ErrorCode::FrameContractViolation,
                              "source_point_ids count is inconsistent with point cloud size");
  }
  std::unordered_set<std::uint64_t> unique_ids;
  unique_ids.reserve(input.source_point_ids.size());
  for (std::uint64_t id : input.source_point_ids) {
    if (!unique_ids.insert(id).second) {
      return ErrorStatus::error(ErrorCode::FrameContractViolation,
                                "duplicate source_point_ids are not allowed");
    }
  }
  if (input.semantic_labels && input.semantic_labels->size() != size) {
    return ErrorStatus::error(ErrorCode::FrameContractViolation,
                              "semantic_labels count is inconsistent with point cloud size");
  }
  if (input.instance_ids && input.instance_ids->size() != size) {
    return ErrorStatus::error(ErrorCode::FrameContractViolation,
                              "instance_ids count is inconsistent with point cloud size");
  }
  if (input.metadata.dataset_id.empty() || input.metadata.frame_id.empty() ||
      input.metadata.source_sha256.size() != 64) {
    return ErrorStatus::error(ErrorCode::FrameContractViolation,
                              "frame identity field is empty or SHA-256 length is invalid");
  }
  if (input.truth.semantic == TruthAvailability::Required &&
      !input.semantic_labels) {
    return ErrorStatus::error(ErrorCode::FrameContractViolation,
                              "required semantic truth is missing");
  }
  if (input.truth.instance == TruthAvailability::Required &&
      !input.instance_ids) {
    return ErrorStatus::error(ErrorCode::FrameContractViolation,
                              "required instance truth is missing");
  }
  return ErrorStatus::success();
}

FrameInput PcdAdapter::load(const FrameSpec& spec) const {
  if (spec.metadata.dataset_id.empty() || spec.metadata.frame_id.empty() ||
      spec.metadata.source_sha256.size() != 64) {
    fail(ErrorCode::FrameIdentityMismatch, "invalid FrameSpec identity field");
  }
  if (!std::filesystem::is_regular_file(spec.point_cloud_path) ||
      !std::filesystem::is_regular_file(spec.truth_path)) {
    fail(ErrorCode::IoError, "PCD or truth file does not exist");
  }
  if (identity::combinedSourceSha256(spec.point_cloud_path, spec.truth_path) !=
      spec.metadata.source_sha256) {
    fail(ErrorCode::SourceHashMismatch, "PCD/truth combined SHA-256 mismatch");
  }
  static_assert(sizeof(float) == 4, "synthetic PCD requires 32-bit float");
  if (!std::numeric_limits<float>::is_iec559) {
    fail(ErrorCode::PcdContractViolation,
         "synthetic PCD requires an IEEE-754 float32 platform");
  }

  std::ifstream pcd(spec.point_cloud_path, std::ios::binary);
  if (!pcd) fail(ErrorCode::IoError, "cannot open PCD file");
  const auto [point_count, payload_start] = readPcdHeader(pcd);
  pcd.seekg(0, std::ios::end);
  const std::streamoff payload_size = pcd.tellg() - payload_start;
  if (payload_size != static_cast<std::streamoff>(point_count * 16U)) {
    fail(ErrorCode::PcdContractViolation, "PCD binary length is inconsistent with point count");
  }
  pcd.seekg(payload_start);

  FrameInput input;
  input.metadata = spec.metadata;
  input.truth = spec.truth;
  input.cloud->reserve(point_count);
  input.source_point_ids.reserve(point_count);
  for (std::size_t index = 0; index < point_count; ++index) {
    std::array<unsigned char, 16> bytes{};
    pcd.read(reinterpret_cast<char*>(bytes.data()), bytes.size());
    if (!pcd) fail(ErrorCode::PcdContractViolation, "PCD binary ends early");
    pcl::PointXYZI point;
    point.x = decodeLittleEndianFloat(bytes.data());
    point.y = decodeLittleEndianFloat(bytes.data() + 4);
    point.z = decodeLittleEndianFloat(bytes.data() + 8);
    point.intensity = decodeLittleEndianFloat(bytes.data() + 12);
    input.cloud->push_back(point);
    input.source_point_ids.push_back(static_cast<std::uint64_t>(index));
  }
  input.cloud->width = static_cast<std::uint32_t>(point_count);
  input.cloud->height = 1;
  input.cloud->is_dense = false;

  const boost::json::object truth = readTruth(spec.truth_path);
  requireExactFields(
      truth,
      {"schema_version", "frame_id", "generator_version", "seed", "profile",
       "parameter_summary", "point_count", "points", "ground_label",
       "instance_id", "finite"},
      "truth top level");
  if (requireInteger(truth.at("schema_version"), "truth schema_version") != 1 ||
      requireString(truth.at("generator_version"), "truth generator_version") !=
          kGeneratorVersion) {
    fail(ErrorCode::TruthContractViolation,
         "invalid truth schema_version or generator_version");
  }
  if (requireInteger(truth.at("seed"), "truth seed") < 0) {
    fail(ErrorCode::TruthContractViolation, "truth seed must be a non-negative integer");
  }
  const std::string profile =
      requireString(truth.at("profile"), "truth profile");
  const ProfileContract contract = profileContract(profile);
  if (spec.metadata.dataset_id != contract.dataset_id) {
    fail(ErrorCode::TruthContractViolation,
         "truth profile is inconsistent with FrameSpec dataset_id");
  }
  if (requireString(truth.at("frame_id"), "truth frame_id") !=
          spec.metadata.frame_id ||
      requireInteger(truth.at("point_count"), "truth point_count") !=
          static_cast<std::int64_t>(point_count)) {
    fail(ErrorCode::FrameIdentityMismatch,
         "truth frame_id or point_count is inconsistent with FrameSpec/PCD");
  }
  if (point_count < contract.min_points || point_count > contract.max_points) {
    fail(ErrorCode::TruthContractViolation,
         "truth point_count is out of range for the profile contract");
  }
  validateParameterSummary(truth.at("parameter_summary"));

  const boost::json::value& points_value = truth.at("points");
  const boost::json::value& labels_value = truth.at("ground_label");
  const boost::json::value& instances_value = truth.at("instance_id");
  const boost::json::value& finite_value = truth.at("finite");
  if (!points_value.is_array() || !labels_value.is_array() ||
      !instances_value.is_array() || !finite_value.is_array() ||
      points_value.as_array().size() != point_count ||
      labels_value.as_array().size() != point_count ||
      instances_value.as_array().size() != point_count ||
      finite_value.as_array().size() != point_count) {
    fail(ErrorCode::TruthContractViolation,
         "truth point objects or top-level array lengths do not match the PCD point count");
  }

  input.semantic_labels.emplace();
  input.instance_ids.emplace();
  input.semantic_labels->reserve(point_count);
  input.instance_ids->reserve(point_count);
  std::set<std::string> represented_families;
  std::size_t finite_obstacles = 0;
  for (std::size_t index = 0; index < point_count; ++index) {
    const boost::json::value& point_value = points_value.as_array()[index];
    if (!point_value.is_object()) {
      fail(ErrorCode::TruthContractViolation, "truth per-point entry must be an object");
    }
    const boost::json::object& point = point_value.as_object();
    std::set<std::string> actual_fields;
    for (const auto& entry : point) actual_fields.emplace(entry.key());
    const std::set<std::string> required_fields = {
        "ground_label", "instance_id", "finite", "scene_family"};
    const std::set<std::string> allowed_fields = {
        "ground_label", "instance_id", "finite", "scene_family",
        "nonfinite_reason"};
    for (const std::string& required : required_fields) {
      if (actual_fields.count(required) == 0) {
        fail(ErrorCode::TruthContractViolation,
             "truth per-point object is missing a required field");
      }
    }
    for (const std::string& actual : actual_fields) {
      if (allowed_fields.count(actual) == 0) {
        fail(ErrorCode::TruthContractViolation,
             "truth per-point object contains an unknown field");
      }
    }

    const std::int64_t label =
        requireInteger(point.at("ground_label"), "truth ground_label");
    const std::int64_t instance =
        requireInteger(point.at("instance_id"), "truth instance_id");
    const bool declared_finite =
        requireBool(point.at("finite"), "truth finite");
    const std::string family =
        requireString(point.at("scene_family"), "truth scene_family");
    const std::int64_t top_label = requireInteger(
        labels_value.as_array()[index], "truth top level ground_label");
    const std::int64_t top_instance = requireInteger(
        instances_value.as_array()[index], "truth top level instance_id");
    const bool top_finite =
        requireBool(finite_value.as_array()[index], "truth top level finite");
    if ((label != -1 && label != 0 && label != 1) || instance < 0 ||
        label != top_label || instance != top_instance ||
        declared_finite != top_finite) {
      fail(ErrorCode::TruthContractViolation,
           "truth per-point object is inconsistent with the top-level label arrays or has an invalid value");
    }
    if (!isSceneFamily(family)) {
      fail(ErrorCode::TruthContractViolation, "invalid truth scene_family");
    }
    represented_families.insert(family);
    if (isFinitePoint((*input.cloud)[index]) != declared_finite) {
      fail(ErrorCode::TruthContractViolation,
           "truth finite is inconsistent with the PCD four-field finiteness");
    }
    if (!declared_finite) {
      const auto reason = point.if_contains("nonfinite_reason");
      if (label != -1 || instance != 0 || family != "nonfinite" || !reason ||
          !reason->is_string()) {
        fail(ErrorCode::TruthContractViolation,
             "non-finite point must declare ignore/instance=0/nonfinite/reason");
      }
    } else if (label == 1 && instance != 0) {
      fail(ErrorCode::TruthContractViolation, "ground point instance_id must be 0");
    } else if (label == 0 && instance == 0) {
      fail(ErrorCode::TruthContractViolation, "obstacle point instance_id must be non-zero");
    } else if (label == -1) {
      fail(ErrorCode::TruthContractViolation, "finite point cannot use the ignore label");
    }
    if (declared_finite && label == 0) ++finite_obstacles;

    input.semantic_labels->push_back(
        label == 1 ? SemanticLabel::Ground
                   : (label == 0 ? SemanticLabel::Obstacle
                                 : SemanticLabel::Ignore));
    if (static_cast<std::uint64_t>(instance) >
        std::numeric_limits<std::uint32_t>::max()) {
      fail(ErrorCode::TruthContractViolation, "instance_id is out of uint32 range");
    }
    input.instance_ids->push_back(static_cast<std::uint32_t>(instance));
  }
  if (represented_families.size() != kSceneFamilies.size()) {
    fail(ErrorCode::TruthContractViolation,
         "each truth frame must cover all fixed scene families");
  }
  const double obstacle_density =
      static_cast<double>(finite_obstacles) / static_cast<double>(point_count);
  if (obstacle_density < 0.15 || obstacle_density > 0.38) {
    fail(ErrorCode::TruthContractViolation,
         "truth obstacle density is out of range for the profile contract");
  }

  const ErrorStatus status = validateFrameInput(input);
  if (!status.ok()) fail(status.code, status.message);
  return input;
}

}  // namespace lidar_ground_cluster
