#include "lidar_ground_cluster/metrics.h"

#include <algorithm>
#include <cmath>
#include <map>
#include <set>
#include <tuple>
#include <utility>

namespace lidar_ground_cluster {
namespace {

bool requiresTruth(TruthAvailability availability) {
  return availability == TruthAvailability::Required;
}

bool permitsTruth(TruthAvailability availability) {
  return availability != TruthAvailability::Absent;
}

std::optional<double> ratio(std::size_t numerator, std::size_t denominator) {
  if (denominator == 0U) return std::nullopt;
  return static_cast<double>(numerator) / static_cast<double>(denominator);
}

BinaryClassMetrics binaryMetrics(const std::vector<bool>& prediction,
                                 const std::vector<bool>& truth) {
  BinaryClassMetrics metrics;
  for (std::size_t index = 0; index < prediction.size(); ++index) {
    if (prediction[index] && truth[index]) ++metrics.true_positive;
    if (prediction[index] && !truth[index]) ++metrics.false_positive;
    if (!prediction[index] && truth[index]) ++metrics.false_negative;
  }
  metrics.precision = ratio(metrics.true_positive,
                            metrics.true_positive + metrics.false_positive);
  metrics.recall = ratio(metrics.true_positive,
                         metrics.true_positive + metrics.false_negative);
  metrics.f1 = ratio(2U * metrics.true_positive,
                     2U * metrics.true_positive + metrics.false_positive +
                         metrics.false_negative);
  return metrics;
}

std::array<double, 3> centroid(
    const std::set<std::uint64_t>& ids,
    const std::map<std::uint64_t, std::size_t>& source_index,
    const FrameInput& input) {
  std::array<double, 3> value{};
  for (const std::uint64_t id : ids) {
    const pcl::PointXYZI& point = input.cloud->at(source_index.at(id));
    value[0] += point.x;
    value[1] += point.y;
    value[2] += point.z;
  }
  for (double& coordinate : value) coordinate /= ids.size();
  return value;
}

double centroidDistance(const std::set<std::uint64_t>& lhs,
                        const std::set<std::uint64_t>& rhs,
                        const std::map<std::uint64_t, std::size_t>& source_index,
                        const FrameInput& input) {
  const auto a = centroid(lhs, source_index, input);
  const auto b = centroid(rhs, source_index, input);
  const double dx = a[0] - b[0];
  const double dy = a[1] - b[1];
  const double dz = a[2] - b[2];
  return std::sqrt(dx * dx + dy * dy + dz * dz);
}

std::size_t intersectionSize(const std::set<std::uint64_t>& lhs,
                             const std::set<std::uint64_t>& rhs) {
  std::vector<std::uint64_t> intersection;
  std::set_intersection(lhs.begin(), lhs.end(), rhs.begin(), rhs.end(),
                        std::back_inserter(intersection));
  return intersection.size();
}

void fail(QualityReport& report, bool required, const std::string& message) {
  report.status = QualityStatus::Failed;
  report.required_failure = report.required_failure || required;
  report.errors.push_back(message);
}

}  // namespace

QualityReport evaluateTruth(const FrameResult& result, const FrameInput& input) {
  QualityReport report;
  report.semantic.capability = input.truth.semantic;
  report.instance.capability = input.truth.instance;
  report.semantic.truth_present =
      permitsTruth(input.truth.semantic) && input.semantic_labels.has_value();
  report.instance.truth_present =
      permitsTruth(input.truth.instance) && input.semantic_labels.has_value() &&
      input.instance_ids.has_value();
  const bool semantic_required = requiresTruth(input.truth.semantic);
  const bool instance_required = requiresTruth(input.truth.instance);

  if (!result.status.ok()) {
    fail(report, semantic_required || instance_required,
         "pipeline failed, cannot evaluate truth quality");
    return report;
  }
  if (result.metadata.dataset_id != input.metadata.dataset_id ||
      result.metadata.frame_id != input.metadata.frame_id ||
      result.metadata.source_sha256 != input.metadata.source_sha256) {
    fail(report, true, "FrameResult identity is inconsistent with FrameInput");
    return report;
  }

  std::map<std::uint64_t, std::size_t> source_index;
  for (std::size_t index = 0; index < input.source_point_ids.size(); ++index) {
    if (!source_index.emplace(input.source_point_ids[index], index).second) {
      fail(report, true, "FrameInput contains a duplicate source_point_id");
      return report;
    }
  }
  if (!input.cloud || input.cloud->size() != input.source_point_ids.size()) {
    fail(report, true, "FrameInput point count is inconsistent with source_point_id count");
    return report;
  }
  if (input.semantic_labels &&
      input.semantic_labels->size() != input.source_point_ids.size()) {
    fail(report, semantic_required, "semantic_labels length is inconsistent");
    return report;
  }
  if (input.instance_ids &&
      input.instance_ids->size() != input.source_point_ids.size()) {
    fail(report, instance_required, "instance_ids length is inconsistent");
    return report;
  }
  if (semantic_required && !input.semantic_labels) {
    fail(report, true, "required semantic truth is missing");
  }
  if (instance_required && !input.instance_ids) {
    fail(report, true, "required instance truth is missing");
  }
  if (instance_required && !input.semantic_labels) {
    fail(report, true, "required instance truth is missing a semantic mapping");
  }
  if (!report.errors.empty()) return report;

  std::map<VoxelKey, bool> ground_by_key;
  for (const GroundMaskRecord& item : result.ground_mask) {
    if (!ground_by_key.emplace(item.key, item.ground).second) {
      fail(report, true, "ground_mask contains a duplicate voxel_key");
      return report;
    }
  }
  std::map<VoxelKey, const VoxelRecord*> voxel_by_key;
  std::set<std::uint64_t> projected_sources;
  std::set<std::uint64_t> roi_sources;
  for (const std::uint64_t id : result.roi_source_point_ids) {
    if (source_index.count(id) == 0U || !roi_sources.insert(id).second) {
      fail(report, true, "unknown or duplicate ROI source_point_id");
      return report;
    }
  }
  for (const VoxelRecord& voxel : result.voxel_provenance) {
    if (voxel.contributors.empty() ||
        !voxel_by_key.emplace(voxel.key, &voxel).second) {
      fail(report, true, "voxel provenance is empty or voxel_key is duplicated");
      return report;
    }
    if (ground_by_key.count(voxel.key) == 0U) {
      fail(report, true, "voxel provenance key set is inconsistent with ground_mask");
      return report;
    }
    const bool aggregate_semantic = report.semantic.truth_present;
    const bool aggregate_instance = report.instance.truth_present;
    VoxelTruthRecord aggregate{voxel.key, std::nullopt, std::nullopt};
    std::size_t ground_votes = 0;
    std::size_t obstacle_votes = 0;
    std::set<std::uint32_t> instance_ids;
    for (const std::uint64_t id : voxel.contributors) {
      const auto source = source_index.find(id);
      if (source == source_index.end() || !projected_sources.insert(id).second) {
        fail(report, true, "unknown or duplicate provenance contributor projection");
        return report;
      }
      const std::size_t index = source->second;
      if (input.semantic_labels) {
        const SemanticLabel label = input.semantic_labels->at(index);
        if (label == SemanticLabel::Ground) ++ground_votes;
        if (label == SemanticLabel::Obstacle) ++obstacle_votes;
        if (label == SemanticLabel::Obstacle && input.instance_ids &&
            input.instance_ids->at(index) != 0U) {
          instance_ids.insert(input.instance_ids->at(index));
        }
      }
    }
    if (aggregate_semantic) {
      aggregate.semantic = ground_votes > obstacle_votes
                               ? SemanticLabel::Ground
                               : obstacle_votes > ground_votes
                                     ? SemanticLabel::Obstacle
                                     : SemanticLabel::Ignore;
    }
    if (aggregate_instance) {
      aggregate.instance_ids =
          std::vector<std::uint32_t>(instance_ids.begin(), instance_ids.end());
    }
    if (aggregate_semantic || aggregate_instance) {
      report.voxel_truth.push_back(std::move(aggregate));
    }
  }
  if (ground_by_key.size() != voxel_by_key.size()) {
    fail(report, true, "ground_mask contains a voxel_key without provenance");
    return report;
  }
  if (projected_sources != roi_sources) {
    fail(report, true,
         "voxel provenance contributors must exactly cover the ROI source_point_id set");
    return report;
  }

  std::map<VoxelKey, std::size_t> predicted_cluster_by_key;
  for (std::size_t cluster_index = 0; cluster_index < result.clusters.size();
       ++cluster_index) {
    if (result.clusters[cluster_index].members.empty()) {
      fail(report, true, "cluster must not be empty");
      return report;
    }
    for (const VoxelKey& key : result.clusters[cluster_index].members) {
      const auto voxel = voxel_by_key.find(key);
      if (voxel == voxel_by_key.end() || ground_by_key.at(key) ||
          !predicted_cluster_by_key.emplace(key, cluster_index).second) {
        fail(report, true, "cluster member is not a unique obstacle voxel_key");
        return report;
      }
    }
  }

  if (permitsTruth(input.truth.semantic) && input.semantic_labels) {
    std::vector<bool> predicted_ground;
    std::vector<bool> truth_ground;
    for (std::size_t index = 0; index < input.source_point_ids.size(); ++index) {
      if (input.semantic_labels->at(index) != SemanticLabel::Ignore) {
        ++report.semantic.eligible_denominator;
      }
    }
    for (const auto& [key, voxel] : voxel_by_key) {
      for (const std::uint64_t id : voxel->contributors) {
        const SemanticLabel label = input.semantic_labels->at(source_index.at(id));
        if (label == SemanticLabel::Ignore) continue;
        ++report.semantic.labeled_numerator;
        predicted_ground.push_back(ground_by_key.at(key));
        truth_ground.push_back(label == SemanticLabel::Ground);
      }
    }
    report.semantic.coverage = ratio(report.semantic.labeled_numerator,
                                     report.semantic.eligible_denominator);
    if (!predicted_ground.empty()) {
      report.semantic.status = MetricStatus::Available;
      report.semantic.ground = binaryMetrics(predicted_ground, truth_ground);
      std::vector<bool> predicted_obstacle(predicted_ground.size());
      std::vector<bool> truth_obstacle(truth_ground.size());
      for (std::size_t index = 0; index < predicted_ground.size(); ++index) {
        predicted_obstacle[index] = !predicted_ground[index];
        truth_obstacle[index] = !truth_ground[index];
      }
      report.semantic.obstacle = binaryMetrics(predicted_obstacle, truth_obstacle);
    }
  }

  if (permitsTruth(input.truth.instance) && input.instance_ids &&
      input.semantic_labels) {
    std::map<std::uint32_t, std::set<std::uint64_t>> truth_instances;
    for (std::size_t index = 0; index < input.source_point_ids.size(); ++index) {
      if (input.semantic_labels->at(index) == SemanticLabel::Obstacle &&
          input.instance_ids->at(index) != 0U) {
        truth_instances[input.instance_ids->at(index)].insert(
            input.source_point_ids[index]);
        ++report.instance.eligible_denominator;
      }
    }
    std::vector<std::set<std::uint64_t>> predicted_instances;
    for (const ClusterResult& cluster : result.clusters) {
      std::set<std::uint64_t> predicted;
      for (const VoxelKey& key : cluster.members) {
        for (const std::uint64_t id : voxel_by_key.at(key)->contributors) {
          const std::size_t index = source_index.at(id);
          if (input.semantic_labels->at(index) == SemanticLabel::Obstacle &&
              input.instance_ids->at(index) != 0U) {
            predicted.insert(id);
          }
        }
      }
      if (!predicted.empty()) {
        report.instance.labeled_numerator += predicted.size();
        predicted_instances.push_back(std::move(predicted));
      }
    }
    report.instance.coverage = ratio(report.instance.labeled_numerator,
                                     report.instance.eligible_denominator);
    report.instance.truth_instance_count = truth_instances.size();
    report.instance.predicted_instance_count = predicted_instances.size();
    if (!truth_instances.empty()) {
      struct Candidate {
        double iou;
        std::uint32_t truth_id;
        std::size_t predicted_index;
      };
      std::vector<Candidate> candidates;
      for (const auto& [truth_id, truth_ids] : truth_instances) {
        std::size_t overlaps = 0;
        for (std::size_t index = 0; index < predicted_instances.size(); ++index) {
          const std::size_t intersection =
              intersectionSize(truth_ids, predicted_instances[index]);
          if (intersection != 0U) {
            ++overlaps;
            const std::size_t union_size = truth_ids.size() +
                                           predicted_instances[index].size() -
                                           intersection;
            candidates.push_back({static_cast<double>(intersection) / union_size,
                                  truth_id, index});
          }
        }
        if (overlaps > 1U) ++report.instance.false_splits;
      }
      for (const auto& predicted : predicted_instances) {
        std::size_t overlaps = 0;
        for (const auto& [truth_id, truth_ids] : truth_instances) {
          (void)truth_id;
          if (intersectionSize(predicted, truth_ids) != 0U) ++overlaps;
        }
        if (overlaps > 1U) ++report.instance.false_merges;
      }
      std::sort(candidates.begin(), candidates.end(),
                [](const Candidate& lhs, const Candidate& rhs) {
                  return std::tie(rhs.iou, lhs.truth_id, lhs.predicted_index) <
                         std::tie(lhs.iou, rhs.truth_id, rhs.predicted_index);
                });
      std::set<std::uint32_t> used_truth;
      std::set<std::size_t> used_predicted;
      double centroid_sum = 0.0;
      double size_sum = 0.0;
      for (const Candidate& candidate : candidates) {
        if (used_truth.count(candidate.truth_id) != 0U ||
            used_predicted.count(candidate.predicted_index) != 0U) {
          continue;
        }
        used_truth.insert(candidate.truth_id);
        used_predicted.insert(candidate.predicted_index);
        const auto& truth_ids = truth_instances.at(candidate.truth_id);
        const auto& predicted_ids = predicted_instances[candidate.predicted_index];
        centroid_sum += centroidDistance(truth_ids, predicted_ids, source_index,
                                         input);
        size_sum += std::abs(static_cast<double>(truth_ids.size()) -
                             static_cast<double>(predicted_ids.size()));
        ++report.instance.matched_instance_count;
      }
      report.instance.status = MetricStatus::Available;
      report.instance.matching_rate = ratio(report.instance.matched_instance_count,
                                            truth_instances.size());
      if (report.instance.matched_instance_count != 0U) {
        report.instance.matched_centroid_error_m =
            centroid_sum / report.instance.matched_instance_count;
        report.instance.matched_size_error_points =
            size_sum / report.instance.matched_instance_count;
      }
    }
  }

  if (report.semantic.status == MetricStatus::Available ||
      report.instance.status == MetricStatus::Available) {
    report.status = QualityStatus::Passed;
  } else {
    report.status = QualityStatus::NotAvailable;
  }
  return report;
}

}  // namespace lidar_ground_cluster
