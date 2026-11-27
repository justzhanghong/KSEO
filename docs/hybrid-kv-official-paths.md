# 混合KV模型：官方共享池与PD方案资格

这是候选准备步骤，不是模型兼容或性能通过证明。先固定权重、tokenizer、官方vLLM源码、Python、Torch/CUDA/CXX ABI和connector身份，再进入≤100000完整输入的优化测试。现有有效速度保留原版本；不改任务分发网关及官方Attention／MoE算子。

## 1. 区分实现与依赖

本次独立CPU发现的目标解释器是Python 3.12.13、vLLM 0.34.0、Torch 2.14.0+cu130、CUDA 13.0、CXX11 ABI=true；Mooncake CUDA13包0.3.14及NIXL 1.5.0可导入，LMCache尚未安装。导入前后Torch CUDA均未初始化。这只能证明该环境的依赖发现与导入，不能外推到其它镜像，也没有模型传输信用。

当前官方vLLM的MooncakeStore实现含混合组和Mamba布局路径，MooncakeConnector含GDN／MambaSpec处理。后续需要实际资格，不能根据旧版本issue直接宣布当前不支持。混合组不能只保存Attention KV而遗漏循环状态；实际block几何、缓存模式和TP布局须从本模型日志核对。

## 2. 两条现成路径

- **原生MooncakeStore／PD：**按[官方V1方案](https://github.com/kvcache-ai/Mooncake/blob/main/docs/source/deployment/integrations/vllm/kv-cache-storage.md)准备独立Store、完整混合组和各P／D端。先验证同机跨实例写入／读取、状态正确性、排空和释放，再做相同资源的收益对照。官方示例模型通过不代表本模型通过；示例proxy不能替换原任务网关，PD编排放在模型服务部署侧。
- **外部LMCache＋Mooncake：**依据[版本与加载说明](https://docs.lmcache.ai/getting_started/compatibility.html)在独立环境固定官方LMCache版本／commit、构建依赖与wheel SHA。当前vLLM factory支持显式外部模块路径；bundled connector与外部实现要分别核对，名字相同不表示实现相同。不得向正在测量的冻结环境安装包。

外部模块的配置形式如下，只有相应版本的ABI、导入和完整组资格通过后才可采用：

```json
{
  "kv_connector": "LMCacheMPConnector",
  "kv_connector_module_path": "lmcache.integration.vllm.lmcache_mp_connector",
  "kv_role": "kv_both"
}
```

[Qwen3.5方案](https://docs.lmcache.ai/recipes/qwen3_5.html)与[混合模型说明](https://docs.lmcache.ai/mp/hybrid_models.html)用于确定分组保存与恢复要求，不能把其它型号的验证移作35B-A3B-AWQ证明。文本、图文KV分别验收；数值／局部得分比较保留原冻结门槛，不要求未经约定的逐位一致。

## 3. 资格与成对测试

1. 冻结模型、运行时、插件和配置，记录模型／缓存组、TP、KV dtype、后端和block几何；按[共享隔离说明](https://github.com/kvcache-ai/Mooncake/blob/main/docs/source/deployment/kv-cache-sharing-and-isolation.md)隔离不兼容实例。仅换namespace不等于物理冷缓存。
2. 在自有独立资源验证导入、原生配置和空闲GPU。RDMA还需核对设备与内存注册；[LMCache Mooncake L2](https://docs.lmcache.ai/mp/l2_storage/mooncake_store.html)的原生扩展构建要求单独冻结。TCP仅作相应功能对照，不能标为RDMA性能。
3. 实际从空池写入，在另一个实例读取同一批key／字节，保存两个进程的SDK／HTTP原件、完整组证据和局部oracle。缓存计数与数值正确性分别判断，SDK字节不冒称网络线速字节。
4. 通过核心API和错误／取消／释放检查后，以同GPU、同负载比较无共享与共享、非PD与PD；若布局同时变化，结论限定为整套配置差异。网关源码与分发逻辑保持冻结。
5. 每个正式点开始前停止新增并排空异步写入，清空全部自有GPU、实例、P／D及L1／Store池，独立证明空状态和新epoch；原始性能case逐项审计、逐项更新报告。故障与恢复另测，不混入稳定性窗口。

这些步骤完成后才将候选纳入最终选择。1200样本、三小时、长输入及[最终20分钟冷曲线](tpgs-final-curve.md)留最佳配置选定并稳定后；仍按预冻结大步长粗扫、32／16／8／4细化，最小4，一并发一有效轮，不重复已有有效点。
