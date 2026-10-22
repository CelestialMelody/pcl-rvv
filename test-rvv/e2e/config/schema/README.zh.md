# 配置模式

本目录只保存共享 harness 的 build、PCL module set（PCL 模块集合）、board 和退出状态合同
的 JSON Schema（结构约束）。Dataset/experiment schema 随应用保存在
`apps/<app_id>/config/schema/`，由对应 RuntimeAdapter（运行时适配器）提供；根级目录不再保留
这两类应用配置 schema。
各合同按自身 schema version 校验，并拒绝未知字段、缺失必填字段、非法枚举、非有限数值和
不一致的跨字段组合；当前 board schema 为 version 3，其余共享合同按各自声明版本执行。

共享解析器对 build/board 等根级配置使用本目录；dataset/experiment 由应用 adapter 选择其
app-local schema，再执行语义校验和环境变量解析。完整合同见
[配置说明](../../doc/configuration.zh.md)。
