"""ScanOdometry 应用本地运行合同包。

本包做什么：把 Phase 1-4 在共享 RuntimeAdapter ABI（运行时适配器接口）出现前实现的
app-local 运行合同按职责拆成可独立单元测试的模块，供 Phase 5 的 ``runtime_adapter.py``
直接委托。这里不导入 ``runner``，也不定义 ``SchemaContract``、``ParsedAppOutput`` 等
Phase 5 才提供的共享类型。

导入约定（重要）：模块之间只用**相对导入**（例如 ``from .contract_primitives import``），
不使用 ``from runtime...`` 这类依赖“应用目录恰好位于 ``sys.path``”的顶层绝对导入。原因：
Phase 5 的共享 loader 会用 ``importlib.util.spec_from_file_location`` 以唯一模块名动态加载
``runtime_adapter.py``，此时应用目录不在 Python 搜索路径内；adapter 与各职责模块都必须能被
静态解析为 ``apps.<app_id>.runtime.<module>``。禁止在本包内修改 ``sys.path`` 或做动态
app-local import。

模块导航（文件名即职责）：

- ``contract_primitives``：错误类型、规范 JSON 字节、SHA-256、位姿合同原语；
- ``config_schema``：dataset/experiment schema、字段登记与合同 bundle 加载；
- ``frame_manifest``：帧对清单、输入路径与声明摘要的组合身份；
- ``input_parsing``：ASCII XYZ PCD 与 provided TSV 输入解析；
- ``output_contract``：严格 JSONL 读取、真值误差与 Phase 4 输出记录校验；
- ``fixture_generator``：确定性合成 fixture 与 manifest 生成。

证据边界：这些模块只证明配置、文件身份和解析行为；它们不调用 PCL，不证明 RVV
路径命中，也不产生性能结论。
"""
