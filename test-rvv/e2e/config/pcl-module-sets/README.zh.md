# PCL 模块集合

每个文件定义一个可复用的 PCL module set（模块集合）。build profile 只保存
`pcl_module_set` 引用；`scripts/pcl_module_set.py` 校验未知模块、重复项和依赖闭包，再生成
完整 `BUILD_<module>=ON/OFF` CMake 参数。

模块集合不是应用注册表。任意应用可以引用适合自己的共享 PCL profile；新增应用或未来调整
当前原型任务时，不需要在 Python 中增加“第几个应用”的分支。
