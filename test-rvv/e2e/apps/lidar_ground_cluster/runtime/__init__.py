"""GroundCluster 应用本地运行合同包。

本包做什么：把 GroundCluster 的 app-local 运行逻辑按职责拆成可独立单元测试的模块，供应用根目录的
``runtime_adapter.py`` 直接委托。这里不导入 ``runner``，也不定义 ``SchemaContract``、
``ParsedAppOutput`` 等 Phase 5 才提供的共享类型。

导入约定（重要）：模块之间只用**相对导入**（例如 ``from .contract_primitives import``），不使用
``from runtime...`` 这类依赖「应用目录恰好位于 ``sys.path``」的顶层绝对导入。原因：Phase 5 的共享
loader 用 ``importlib.util.spec_from_file_location`` 以唯一模块名动态加载 ``runtime_adapter.py``，
此时应用目录不在 Python 搜索路径内；adapter 与各职责模块都必须能被静态解析为
``apps.<app_id>.runtime.<module>``。禁止在本包内修改 ``sys.path`` 或做动态 app-local import。

模块导航（文件名即职责，依赖方向自上而下）：

- ``contract_primitives``：错误类型、应用/schema 根路径、冻结合同常量、SHA-256 与非有限值拒绝
  （依赖图叶子，不导入同包其它模块）；
- ``output_parsing``：严格 JSONL 读取、质量/聚类/平面类型、``parse_payload`` 输出合同校验；
- ``config_schema``：dataset/experiment app-local schema 与跨字段语义校验；
- ``argument_expansion``：C++ argv 展开（synthetic 与 SemanticKITTI 两种数据源）；
- ``correctness_comparator``：门禁列表与整体正确性判定；
- ``board_arguments``：板卡部署 argv（复用 ``argument_expansion``）。

历史说明：Phase 5B 曾把上述职责集中放在单文件 ``runtime_support.py``，使不同输入输出、错误处理和副作用
边界难以由调用者独立理解。Phase 5B-S 按职责拆入本包并删除该单文件，不保留 re-export、别名或兼容导入。

证据边界：这些模块只证明配置、argv、解析与比较行为；它们不调用 PCL，不证明 RVV 路径命中，也不产生
性能结论。
"""
