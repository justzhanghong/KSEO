# 完整源画像驱动的Qwen合成payload

已生成46848条／22495个会话，238个gzip分片共316277730字节。它们基于KSEO72K基础文本和已发布的真实请求长度、会话及到达画像合成，不含原Mongo业务正文；不是原始HTTP重放，也不是模型性能实测。

原manifest原样保留：生成器自检tokenizer_verified不等于独立审计通过，independent_full_tokenizer_audit_pending仍为true。独立全量官方tokenizer审计现已通过全部46848条，外部证书及逐请求证明在[independent-audit-v1](independent-audit-v1/dataset_audit.json)。原manifest不手改为通过。实际3小时模型回放尚未完成。

源数据、353小时排名和选定8峰时见同级business-replay-v3。目标是Qwen3.5-35B-A3B-AWQ-4bit原生262144 token，包含完整模板和原输出预算；源偏移按3/8压缩为10800秒，会话顺序保留。4873条预期上下文超限请求保留在数据中，355次输入缺失插补及预算／思考处理由每条记录说明；实际拒绝仍须服务HTTP错误体独立证明，不能提前把这些请求算作成功或从计划消失。

每个分片的请求数、字节和SHA256、完整逻辑身份、实际生成器SHA及官方tokenizer四文件身份均在manifest.json。可移植生成器见examples/adapters/serving_prepare_replay_payloads.py；原件保留实际生成身份，不为迁移路径改写。

CPU可重建完整SQLite索引：

```bash
PYTHONPATH=src python3 -m kseo.serving_replay_index --dataset-manifest data/business-replay-target-complete-v1/manifest.json --source-manifest data/business-replay-v3/manifest.json --out /absolute/task_root/replay_index
```

完整数据核对和独立官方tokenizer流程见docs/replay-data-integrity.md；实际回放与独立整轮验收见docs/replay-load.md。全部原预算、未知字段及超限比例照实保留，不截断长输入或缩短输出／thinking预算换取速度。

该证书核对全部分片与源画像、完整模板token数、原预算、会话顺序及LCP，并在CPU核验后重新逐行读取；不包含模型/API/速度信用。证书绑定index_sha256；本地重建索引若SHA不同，须重新独立审计，不能套用该证书。
