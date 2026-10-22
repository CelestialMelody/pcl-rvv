# 数据目录

`fixtures/` 保存可以提交的小型自动测试夹具；`generated/` 保存由脚本生成的合成点云和
真值，并由 Git 忽略。仓库不保存真实 SemanticKITTI 数据、未经脱敏的采集数据或个人路径。

合成数据必须记录生成器版本、固定 seed、规模档案、帧数和 SHA-256，使干净克隆能够重建
相同字节。运行：

```bash
make -C test-rvv/e2e --no-print-directory prepare_synthetic_smoke APP_ID=lidar_ground_cluster
```

真实数据只读准备、许可证边界和清单规则见
[数据源说明](../doc/data-sources.zh.md)。
