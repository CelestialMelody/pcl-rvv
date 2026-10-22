// ScanOdometry 开发预览的冻结范围与阶段 ID。
//
// 这些常量同时被应用实现、单元测试和结果输出使用，确保「已验证范围」只有一处真相，
// 并被写进每份机器可读结果，避免窄范围结论被外推。
//
// 第一版只冻结一种组合；扩展必须独立批准并记录在 point_type_expansion_queue 中。

#ifndef SCAN_ODOMETRY_SCOPE_H
#define SCAN_ODOMETRY_SCOPE_H

namespace scan_odometry {

// 冻结范围：row source / point type / Scalar / dense / 最小点数。
inline constexpr const char* kFrozenRowSource = "ordered-cloud-pair";
inline constexpr const char* kFrozenPointType = "pcl::PointXYZ";
inline constexpr const char* kFrozenScalar = "float";
inline constexpr bool kFrozenDense = true;
inline constexpr int kMinPointsForSvd = 16;

// 未覆盖范围。这些是显式排除项，不是「尚未测试」的模糊表述。
inline constexpr const char* kUncoveredRowSources[] = {
    "source-indexed-cloud-pair", "dual-indices-cloud-pair", "correspondence-pair"};
inline constexpr const char* kUncoveredPointTypes[] = {"pcl::PointXYZI", "pcl::PointXYZRGB"};
inline constexpr const char* kUncoveredScalars[] = {"double"};
inline constexpr const char* kUncoveredLayouts[] = {"non-dense", "custom-xyz-aos"};

// 合成数据规模（第一版）。
inline constexpr int kFrames = 6;
inline constexpr int kPointsPerFrame = 512;

// 冻结阶段 ID。计时按此分组，且必须区分 PCL 调用与应用程序记账开销。
inline constexpr const char* kStageLoadDecode = "load_decode";
inline constexpr const char* kStageValidatePrepare = "validate_prepare";
inline constexpr const char* kStageCentroidCovariance = "centroid_covariance";
inline constexpr const char* kStageCorrespondenceBuild = "correspondence_build";
inline constexpr const char* kStageTransformEstimation = "transform_estimation";
inline constexpr const char* kStageCloudTransform = "cloud_transform";
inline constexpr const char* kStageResidualQuality = "residual_quality";

// 正确性阈值（第一版，合成数据无噪声，因此阈值为数值精度量级）。
inline constexpr double kMaxRotationErr = 1e-3;
inline constexpr double kMaxTranslationErr = 1e-3;
inline constexpr double kMaxMeanResidual = 1e-3;

// 证据角色：本应用当前的开发回路产物不构成正式性能证据。
inline constexpr const char* kRunMode = "developer_preview";
inline constexpr const char* kEvidenceRole = "developer_preview";
inline constexpr bool kPerformanceConclusionAllowed = false;

}  // namespace scan_odometry

#endif  // SCAN_ODOMETRY_SCOPE_H
