# 数据集配置

本目录登记数据格式、adapter（适配器）、根目录环境变量、帧清单、清单 SHA-256、真值能力
和许可证信息。

- `synthetic-v1.yaml`：5 帧 smoke（冒烟）数据，可由固定 seed 重建；
- `synthetic-standard.yaml`：30 帧标准合成数据；
- `synthetic-stress.yaml`：100 帧压力合成数据；
- `semantickitti-fixture-v1.yaml`：仅用于自动测试的小型格式夹具；
- `semantickitti-v1.yaml`：真实数据的不可用哨兵模板，不能直接形成实验结论。

合成文件输出到被忽略的 `data/generated/`。真实 SemanticKITTI 清单和本地配置也必须保存在
被忽略目录。具体准备方式见 [数据源说明](../../../../doc/data-sources.zh.md)。
