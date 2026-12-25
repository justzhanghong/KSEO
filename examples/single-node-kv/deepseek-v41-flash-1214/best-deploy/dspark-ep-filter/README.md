# DeepSeek-V4.1 DSpark EP 权重过滤修复

DSpark V4.1 草稿架构复用主模型配置。EP 权重预过滤必须采用实际草稿专家计数 dspark_n_routed_experts。当前 1214 checkpoint 主模型 384、草稿 128 专家，EP8 下分别为每 rank 48 和 16。原错误分配使 7 个 rank 的16个预期本地草稿专家全部不在过滤保留集合；修正仅针对 DSparkV41DraftModel，主模型及其他架构原逻辑保留。

应用前校验明确的镜像及 source SHA，生成候选专属源副本，执行 CPU 专家分区对照、checkpoint 专家索引核验和模型加载日志检查。在真实标准 DSpark 拒绝采样下观察实际草稿 token 与接受 token 计数及功能回归，正式性能按固定 AgentX 口径验收。公开相关修复与验证见 vLLM #70841、#72728，InferenceX #5091。

补丁使用零上下文 diff，应用前核对 manifest 中精确源 SHA；Git 应用使用 git apply --unidiff-zero，实际结果核对补丁后 SHA。
