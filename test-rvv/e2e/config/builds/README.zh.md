# 构建配置

本目录只保留两个主构建档案：`baseline` 和 `rvv`。它们分别描述 PCL 显式 RVV、Eigen RVV、
编译器自动向量化、ISA、ABI、角色、模块集合和构建身份环境变量。

正式的 performance/ablation（性能/消融）构建档案不属于当前接口。构建器仍从实际编译命令、ELF、依赖、工具链
和源码重算当前身份；YAML 不自行授予认证。
