# 三小时回放数据的完整性

这是数据准备流程。尚未完成46848条数据全量目标tokenizer审计和真实三小时回放，不能据此写稳定性通过。标准并发261持续负载与并发351源画像回放分开记账。

## 数据与完整会话

源画像[manifest](../data/business-replay-v3/manifest.json)来自最近15个工作日选出的8个高峰小时，保留全部46848个请求ID、到达偏移、会话、用量、原输出预算和thinking字段。原始正文/HTTP内容没有采集，目标payload使用KSEO72K合成；源用量和缓存提示不能冒充Qwen实际usage或缓存命中。

缺失正用量按完整源会话的正数中位数填补，会话无正数时使用全局正数中位数；每次填补及最小模板开销调整显式记录。原max_tokens及numeric thinking预算保留，超出256K的请求也保留并标记预期上下文拒绝，不截断输入或缩小预算。未知原输出预算使用原生剩余上下文，且不降低numeric thinking预算。原错误元数据保留；不会声称合成数据重现了源错误原因。目标不支持的effort值保留在源画像中并标记未转发，不能把该转换称完全等价的原始内容回放。

新[完整会话子集](../data/business-replay-target-pilot-v2/manifest.json)包含预先选定的6个完整会话、9条实际合成payload，已逐条用官方Qwen tokenizer核对长度、完整token ID摘要、原预算、thinking和前后请求LCP。保留原始全局ordinal，不改成全量数据。旧9条边界试样的会话填补仅依据被抽中的会话成员，不能替代全量会话口径；全量数据必须独立逐条审计，子集通过不作该项通过。

## 生成与索引

在外部冻结的官方Transformers/tokenizers CPU环境运行，不启动模型推理或使用GPU；workflow核心Python模块仅用标准库。准备[生成配置](../examples/replay-generation-config.json)，替换全部绝对路径，输出和日志放任务目录。固定配置、源文件、模型tokenizer、代码及环境身份后执行：

```bash
"$TOKENIZER_PYTHON" examples/adapters/serving_prepare_replay_payloads.py --config /absolute/task_root/generation.json --workers 16
```

生成器按会话串行、会话之间并行，全部46848条完成后才输出manifest及gzip shards。生成中间SQLite保留，观察原进程至实际终态；观测超时不能触发重启。payload保存实际完整输入与目标token摘要，但其中tokenizer_verified来自生成器，不能替代独立审计。

manifest完成后建立可重建索引：

```bash
PYTHONPATH=src python3 -m kseo.serving_replay_index --dataset-manifest /absolute/task_root/replay_payloads_v1/manifest.json --source-manifest data/business-replay-v3/manifest.json --out /absolute/task_root/replay_index_v1
```

逐shard核对SHA、字节数、请求数；逐行核对全部源ID、ordinal、源画像、payload SHA及原预算。SQLite保留完整原始行的压缩字节、session、到达时间与所有摘要，不能只保留统计值或截断正文。索引收据明确写tokenizer审计pending，不表示该项通过。失败目录保留，禁止覆盖。

## 独立全量tokenizer审计

```bash
"$TOKENIZER_PYTHON" examples/adapters/serving_audit_replay_tokenizer.py --source /absolute/workflow --dataset-manifest /absolute/task_root/replay_payloads_v1/manifest.json --source-manifest /absolute/workflow/data/business-replay-v3/manifest.json --index-directory /absolute/task_root/replay_index_v1 --model /absolute/model --workers 16 --out /absolute/task_root/replay_audit_v1
```

审计器不导入生成器或索引器。首先逐行重读全部源画像、shards及SQLite原始字节，再按完整会话重新套官方模板并tokenize；独立计算填补、原预算、thinking、effort和LCP。每个worker只保留当前会话上一次token序列，避免把所有会话大输入常驻内存。仅在全部请求、所有token摘要与预算均一致，且审计前后文件和代码身份未变时输出dataset_audit.json与逐请求证明。不得手改源manifest中的pending字段冒充独立通过。

这些入口当前针对Qwen3.5 AWQ、262144原生上下文及本schema；换模型需冻结新的模板、预算与上下文合同。通过后仍须接入10800秒、并发351真实SSE回放执行器、逐小时成功率、原生计数和独立资源审计；数据索引或CPU审计不提供模型性能/稳定性信用。当前源画像回放[采集入口](replay-load.md)已接入，完整whole-run业务收据尚待补齐。

## 最终TPGS曲线数据

[指定trace全量画像](../data/final-curve-source-profile-v1/manifest.json)冻结393 traces、98827个模型请求及文件SHA。输入是每块64的局部hash序列，没有原始正文；不能把源in当Qwen实际token数。源输入加记录输出超过262144的有29832条；42条记录输出小于2。目标合成、实际模板核对、会话/子agent拓扑及不支持范围需明确保留，不允许通过max-isl丢请求或max-osl缩预算来伪造全量覆盖。

该画像不是最终曲线结果。最佳配置稳定后再按原[曲线合同](tpgs-final-curve.md)执行，每点固定20分钟、全层冷缓存、一个有效点一轮，粗到细最小步长4。

SQLite索引的只读校验、执行前数据绑定和官方tokenizer adapter均在成功／异常路径显式关闭连接；写入测试也显式关闭。SQLite连接的事务context不等于关闭连接，NFS上保留打开句柄会让临时目录清理失败。此修复不改变数据、预算、统计或独立验收门槛，已冻结运行的旧审计源码保持原样。

完整目标payload现已交付data/business-replay-target-complete-v1，原manifest保留独立审计pending；238分片覆盖46848条，独立全量证书及逐请求证明已另行附加并通过46848条（仅CPU数据完整性，不是3小时模型实测）。旧9条pilot仍只证明原选择范围，不扩充其信用。

Best最终曲线的全部393条匿名源trace已在data/final-curve-source-frozen-v1交付，98827请求、1697显式子Agent标记，独立源SHA／层级位置元数据核验通过。Qwen目标tokenizer、预算与完整拓扑映射另行验证；源预算画像不是最终可支持子集选择，不裁剪后宣称完整覆盖。
