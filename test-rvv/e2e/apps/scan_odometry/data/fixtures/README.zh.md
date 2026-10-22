# scan_odometry 夹具

第一版使用 `runtime.fixture_generator.generate_synthetic_dataset` 和固定 seed 生成确定性合成数据。
`synthetic-standard/` 同时保存两种正式 mode（模式）的 12 个 frame pair（帧对）：正确、outlier
（离群点）、dropout（缺失对应）、共面非共线、共线和重合各一份。两种 mode 复用相同 PCD 原始字节，
但拥有独立 sequence、frame-pair identity（帧对身份）和 mode-specific（模式专属）manifest 字段。

`frame-manifest.json` 登记 source/target/TSV 的逐文件 SHA-256、frame-pair ID、sequence_index、
truth_pose 和 case 标签。生成器拒绝覆盖已存在目录；要重建时必须显式选择新的空目录并先比较字节，
不能覆盖当前正式 fixture。数据配置结构见
[`dataset.schema.yaml`](../../config/schema/dataset.schema.yaml)，消费者映射见
[`field-consumers.yaml`](../../config/field-consumers.yaml)。
