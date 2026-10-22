#include "lidar_ground_cluster/serialization.h"

#include <algorithm>
#include <cmath>
#include <iomanip>
#include <sstream>
#include <stdexcept>
#include <string>

namespace lidar_ground_cluster {
namespace {

std::string escapeJson(const std::string& value) {
  std::ostringstream output;
  for (unsigned char character : value) {
    switch (character) {
      case '\"': output << "\\\""; break;
      case '\\': output << "\\\\"; break;
      case '\b': output << "\\b"; break;
      case '\f': output << "\\f"; break;
      case '\n': output << "\\n"; break;
      case '\r': output << "\\r"; break;
      case '\t': output << "\\t"; break;
      default:
        if (character < 0x20U) {
          output << "\\u" << std::hex << std::setw(4) << std::setfill('0')
                 << static_cast<int>(character) << std::dec;
        } else {
          output << static_cast<char>(character);
        }
    }
  }
  return output.str();
}

const char* stateName(ResultState state) {
  return state == ResultState::Success ? "success" : "error";
}

const char* errorCodeName(ErrorCode code) {
  switch (code) {
    case ErrorCode::None: return "none";
    case ErrorCode::InvalidArgument: return "invalid_argument";
    case ErrorCode::IoError: return "io_error";
    case ErrorCode::PcdContractViolation: return "pcd_contract_violation";
    case ErrorCode::TruthContractViolation: return "truth_contract_violation";
    case ErrorCode::FrameIdentityMismatch: return "frame_identity_mismatch";
    case ErrorCode::SourceHashMismatch: return "source_hash_mismatch";
    case ErrorCode::FrameContractViolation: return "frame_contract_violation";
    case ErrorCode::EmptyInput: return "empty_input";
    case ErrorCode::EmptyAfterCleanup: return "empty_after_cleanup";
    case ErrorCode::EmptyAfterRoi: return "empty_after_roi";
    case ErrorCode::VoxelMappingFailure: return "voxel_mapping_failure";
    case ErrorCode::SacFailure: return "sac_failure";
    case ErrorCode::ClusteringFailure: return "clustering_failure";
    case ErrorCode::TruthEvaluationFailure: return "truth_evaluation_failure";
    case ErrorCode::SerializationFailure: return "serialization_failure";
  }
  return "unknown";
}

void writeFinite(std::ostringstream& output, double value) {
  if (!std::isfinite(value)) {
    throw std::runtime_error("JSONL forbids NaN/Inf numeric values");
  }
  output << std::fixed << std::setprecision(6) << value;
}

void writeKey(std::ostringstream& output, const VoxelKey& key) {
  output << '[' << key.x << ',' << key.y << ',' << key.z << ']';
}

const char* metricStatusName(MetricStatus status) {
  switch (status) {
    case MetricStatus::Available: return "available";
    case MetricStatus::NotAvailable: return "not_available";
    case MetricStatus::Failed: return "failed";
  }
  return "failed";
}

const char* qualityStatusName(QualityStatus status) {
  switch (status) {
    case QualityStatus::Passed: return "passed";
    case QualityStatus::NotAvailable: return "not_available";
    case QualityStatus::Failed: return "failed";
  }
  return "failed";
}

const char* semanticName(SemanticLabel label) {
  switch (label) {
    case SemanticLabel::Ground: return "ground";
    case SemanticLabel::Obstacle: return "obstacle";
    case SemanticLabel::Ignore: return "ignore";
  }
  return "ignore";
}

const char* truthAvailabilityName(TruthAvailability availability) {
  switch (availability) {
    case TruthAvailability::Required: return "required";
    case TruthAvailability::Optional: return "optional";
    case TruthAvailability::Partial: return "partial";
    case TruthAvailability::Absent: return "absent";
  }
  return "absent";
}

void writeOptional(std::ostringstream& output,
                   const std::optional<double>& value) {
  if (value) writeFinite(output, *value);
  else output << "null";
}

void writeBinaryMetrics(std::ostringstream& output,
                        const BinaryClassMetrics& metrics,
                        bool available) {
  output << "{\"tp\":";
  if (available) output << metrics.true_positive;
  else output << "null";
  output << ",\"fp\":";
  if (available) output << metrics.false_positive;
  else output << "null";
  output << ",\"fn\":";
  if (available) output << metrics.false_negative;
  else output << "null";
  output << ",\"precision\":";
  if (available) writeOptional(output, metrics.precision);
  else output << "null";
  output << ",\"recall\":";
  if (available) writeOptional(output, metrics.recall);
  else output << "null";
  output << ",\"f1\":";
  if (available) writeOptional(output, metrics.f1);
  else output << "null";
  output << '}';
}

void writeCount(std::ostringstream& output, std::size_t value, bool available) {
  if (available) output << value;
  else output << "null";
}

}  // namespace

std::string serializeResultBody(const FrameResult& result) {
  std::ostringstream output;
  output << "{\"status\":\"" << stateName(result.status.state)
         << "\",\"error\":{\"code\":\"" << errorCodeName(result.status.code)
         << "\",\"message\":\"" << escapeJson(result.status.message)
         << "\"},\"dataset_id\":\"" << escapeJson(result.metadata.dataset_id)
         << "\",\"frame_id\":\"" << escapeJson(result.metadata.frame_id)
         << "\",\"source_sha256\":\""
         << escapeJson(result.metadata.source_sha256) << "\",\"sac_seed\":"
         << result.sac_seed << ",\"timing_mode\":\""
         << (result.timing_mode == TimingMode::Correctness
                 ? "correctness" : "performance")
         << "\",\"counts\":{\"input\":"
         << result.input_point_count << ",\"cleaned\":"
         << result.cleaned_point_count << ",\"roi\":" << result.roi_point_count
         << ",\"voxel\":" << result.voxel_point_count << ",\"ground\":"
         << result.ground_point_count << ",\"obstacle\":"
         << result.obstacle_point_count << '}';
  if (result.timing_mode == TimingMode::Correctness) {
    output << ",\"cleaned_source_point_ids\":[";
    for (std::size_t index = 0;
         index < result.cleaned_source_point_ids.size(); ++index) {
      if (index) output << ',';
      output << result.cleaned_source_point_ids[index];
    }
    output << "],\"roi_source_point_ids\":[";
    for (std::size_t index = 0; index < result.roi_source_point_ids.size();
         ++index) {
      if (index) output << ',';
      output << result.roi_source_point_ids[index];
    }
    output << "],\"voxel_provenance\":[";
    for (std::size_t index = 0; index < result.voxel_provenance.size();
         ++index) {
      if (index) output << ',';
      const VoxelRecord& voxel = result.voxel_provenance[index];
      output << "{\"voxel_key\":";
      writeKey(output, voxel.key);
      output << ",\"centroid_index\":" << voxel.centroid_index
             << ",\"contributors\":[";
      for (std::size_t contributor = 0;
           contributor < voxel.contributors.size(); ++contributor) {
        if (contributor) output << ',';
        output << voxel.contributors[contributor];
      }
      output << "],\"truth_semantic\":";
      const auto truth = std::find_if(
          result.quality.voxel_truth.begin(), result.quality.voxel_truth.end(),
          [&voxel](const VoxelTruthRecord& item) { return item.key == voxel.key; });
      if (truth == result.quality.voxel_truth.end() || !truth->semantic) {
        output << "null";
      } else {
        output << '\"' << semanticName(*truth->semantic) << '\"';
      }
      output << ",\"truth_instance_ids\":";
      if (truth == result.quality.voxel_truth.end() || !truth->instance_ids) {
        output << "null";
      } else {
        output << '[';
        for (std::size_t truth_index = 0;
             truth_index < truth->instance_ids->size(); ++truth_index) {
          if (truth_index) output << ',';
          output << truth->instance_ids->at(truth_index);
        }
        output << ']';
      }
      output << '}';
    }
    output << ']';
  }
  output << ",\"plane_coefficients\":[";
  for (std::size_t index = 0; index < result.plane_coefficients.size(); ++index) {
    if (index) output << ',';
    writeFinite(output, result.plane_coefficients[index]);
  }
  output << ']';
  if (result.timing_mode == TimingMode::Correctness) {
    output << ",\"ground_mask\":[";
    for (std::size_t index = 0; index < result.ground_mask.size(); ++index) {
      if (index) output << ',';
      output << "{\"voxel_key\":";
      writeKey(output, result.ground_mask[index].key);
      output << ",\"ground\":"
             << (result.ground_mask[index].ground ? "true" : "false") << '}';
    }
    output << ']';
  }
  output << ",\"clusters\":[";
  for (std::size_t index = 0; index < result.clusters.size(); ++index) {
    if (index) output << ',';
    const ClusterResult& cluster = result.clusters[index];
    output << '{';
    if (result.timing_mode == TimingMode::Correctness) {
      output << "\"members\":[";
      for (std::size_t member = 0; member < cluster.members.size(); ++member) {
        if (member) output << ',';
        writeKey(output, cluster.members[member]);
      }
      output << "],";
    } else {
      output << "\"member_count\":" << cluster.members.size() << ',';
    }
    output << "\"centroid\":[";
    for (std::size_t coordinate = 0; coordinate < cluster.centroid.size();
         ++coordinate) {
      if (coordinate) output << ',';
      writeFinite(output, cluster.centroid[coordinate]);
    }
    output << "]}";
  }
  output << ']';
  if (result.timing_mode == TimingMode::Correctness) {
    output << ",\"quality\":{\"status\":\""
           << qualityStatusName(result.quality.status)
           << "\",\"required_failure\":"
           << (result.quality.required_failure ? "true" : "false")
           << ",\"errors\":[";
    for (std::size_t index = 0; index < result.quality.errors.size(); ++index) {
      if (index) output << ',';
      output << '\"' << escapeJson(result.quality.errors[index]) << '\"';
    }
    const bool semantic_available =
        result.quality.semantic.status == MetricStatus::Available;
    const bool instance_available =
        result.quality.instance.status == MetricStatus::Available;
    output << "],\"semantic\":{\"capability\":\""
           << truthAvailabilityName(result.quality.semantic.capability)
           << "\",\"status\":\""
           << metricStatusName(result.quality.semantic.status)
           << "\",\"truth_present\":"
           << (result.quality.semantic.truth_present ? "true" : "false")
           << ",\"labeled_numerator\":";
    writeCount(output, result.quality.semantic.labeled_numerator,
               semantic_available);
    output << ",\"eligible_denominator\":";
    writeCount(output, result.quality.semantic.eligible_denominator,
               semantic_available);
    output << ",\"coverage\":";
    if (semantic_available) writeOptional(output, result.quality.semantic.coverage);
    else output << "null";
    output << ",\"ground\":";
    writeBinaryMetrics(output, result.quality.semantic.ground,
                       semantic_available);
    output << ",\"obstacle\":";
    writeBinaryMetrics(output, result.quality.semantic.obstacle,
                       semantic_available);
    output << "},\"instance\":{\"capability\":\""
           << truthAvailabilityName(result.quality.instance.capability)
           << "\",\"status\":\""
           << metricStatusName(result.quality.instance.status)
           << "\",\"truth_present\":"
           << (result.quality.instance.truth_present ? "true" : "false")
           << ",\"labeled_numerator\":";
    writeCount(output, result.quality.instance.labeled_numerator,
               instance_available);
    output << ",\"eligible_denominator\":";
    writeCount(output, result.quality.instance.eligible_denominator,
               instance_available);
    output << ",\"coverage\":";
    if (instance_available) writeOptional(output, result.quality.instance.coverage);
    else output << "null";
    output << ",\"truth_instance_count\":";
    writeCount(output, result.quality.instance.truth_instance_count,
               instance_available);
    output << ",\"predicted_instance_count\":";
    writeCount(output, result.quality.instance.predicted_instance_count,
               instance_available);
    output << ",\"matched_instance_count\":";
    writeCount(output, result.quality.instance.matched_instance_count,
               instance_available);
    output << ",\"matching_rate\":";
    if (instance_available) writeOptional(output, result.quality.instance.matching_rate);
    else output << "null";
    output << ",\"false_merges\":";
    writeCount(output, result.quality.instance.false_merges, instance_available);
    output << ",\"false_splits\":";
    writeCount(output, result.quality.instance.false_splits, instance_available);
    output << ",\"matched_centroid_error_m\":";
    if (instance_available) writeOptional(output, result.quality.instance.matched_centroid_error_m);
    else output << "null";
    output << ",\"matched_size_error_points\":";
    if (instance_available) writeOptional(output, result.quality.instance.matched_size_error_points);
    else output << "null";
    output << "}}";
  }
  output << ",\"stage_ms\":{\"finite_cleanup_ms\":";
  writeFinite(output, result.timings.finite_cleanup_ms);
  output << ",\"roi_ms\":";
  writeFinite(output, result.timings.roi_ms);
  output << ",\"voxel_grid_ms\":";
  writeFinite(output, result.timings.voxel_grid_ms);
  output << ",\"sac_ms\":";
  writeFinite(output, result.timings.sac_ms);
  output << ",\"ground_removal_ms\":";
  writeFinite(output, result.timings.ground_removal_ms);
  output << ",\"clustering_ms\":";
  writeFinite(output, result.timings.clustering_ms);
  output << ",\"normalization_ms\":";
  writeFinite(output, result.timings.normalization_ms);
  output << "},\"compute_only_ms\":";
  writeFinite(output, result.timings.compute_only_ms);
  output << '}';
  return output.str();
}

std::string wrapTimedJsonl(const std::string& body, double full_e2e_ms,
                           double serialization_ms) {
  if (body.size() < 2 || body.front() != '{' || body.back() != '}' ||
      !std::isfinite(full_e2e_ms) || full_e2e_ms < 0.0 ||
      !std::isfinite(serialization_ms) || serialization_ms < 0.0) {
    throw std::invalid_argument("cannot wrap an invalid JSON body or timing value");
  }
  std::ostringstream output;
  output << body.substr(0, body.size() - 1)
         << ",\"serialization_ms\":";
  writeFinite(output, serialization_ms);
  output << ",\"full_e2e_ms\":";
  writeFinite(output, full_e2e_ms);
  output << "}\n";
  return output.str();
}

std::string serializeErrorJsonl(ErrorCode code, const std::string& message) {
  std::ostringstream output;
  output << "{\"status\":\"error\",\"error\":{\"code\":\""
         << errorCodeName(code) << "\",\"message\":\"" << escapeJson(message)
         << "\"},\"serialization_ms\":0.000000,"
            "\"full_e2e_ms\":0.000000}\n";
  return output.str();
}

}  // namespace lidar_ground_cluster

