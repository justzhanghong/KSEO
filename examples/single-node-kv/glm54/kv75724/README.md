# GLM-5.4 双 TP4 长上下文停滞证据图（2026-12-29）

## 方案与筛选

依据 White 等的 [Campbell EGM](https://doi.org/10.1002/cl2.1125) 预设 PICOS，采用单人检索和源码复核。问题是 Mooncake Store 异步回读结束后，没有运行请求，却有多条已持有 GPU 页的长请求不能进入计算。研究单元为 vLLM V1 调度器及其 KV 分配器。干预为容量预留、共享块估算和准入。对照为现场原镜像同构模块。结局为剩余块是否覆盖预留、长请求可否推进、是否仅靠超时退出。纳入有复现、追踪或可检视代码的缺陷和变更，排除纯抓取错误、仅网络传输未完成及无可比症状的报告。

2026-12-29 通过 GitHub Issues API、PR files、评论串和网页交叉查找。查询包含 vllm-project/vllm 的 `"async" "deadlock" "KV" in:title`、`"parked" "prefill" "deadlock"`、`"async KV" "reservation"`、`"75724" "deadlock"`、`"GLM-5.4" "completed waiting"`，以及 kvcache-ai/Mooncake 的 `vllm "deadlock" "scheduler" KV in:title`。对照 Mooncake 的 WAITING_FOR_REMOTE_KVS、滑窗、异步回读和队列阻塞材料，沿 #65938 评论和交叉链接追查合并状态。检索结果存在重叠，下表按编号去重，列出影响选择的证据。没有找到同硬件、相同模型和连接器的直接复现实验。

## 机制 × 结果

| 机制 | 停滞证据 | 已有干预及选择 | 差距 |
|---|---|---|---|
| 已回读请求占块，尾部不能分配 | [#65938](https://github.com/vllm-project/vllm/issues/65938) 的运行数、等待阶段、计数器和现场一致 | [#75724](https://github.com/vllm-project/vllm/pull/75724) 2026-12-22 合入，选用核心修复 | Issue 为 OffloadingConnector、有推测，现场为 MooncakeStore、无推测 |
| 仅校验本轮分配、滑窗空块被计入持有量 | [#44560](https://github.com/vllm-project/vllm/pull/44560) 引入异步预留，[#65285](https://github.com/vllm-project/vllm/pull/65285) 缓存预留 | #75724 以真实独占页计算上限，完整序列检查同时扣除其他预留，命中共享后刷新预留 | 现场无逐请求分配跟踪。容量例子采用模拟页表 |
| 其他分配者挤占预留 | [#48433](https://github.com/vllm-project/vllm/pull/48433)、[#66379](https://github.com/vllm-project/vllm/pull/66379) | 两个提案均关闭未合并。保留上游对可抢占请求的策略 | 若出现不同争用需另查 |
| 流式输入暂停或读失败 | [#60137](https://github.com/vllm-project/vllm/issues/60137)、[#78323](https://github.com/vllm-project/vllm/issues/78323) | 排除为首选。前者需暂停的流式输入，后者需读取失败及特定排队顺序 | 现场三条 KV 回读已完成，KV 占用接近上限，流式输出与流式输入不同 |
| HiSparse 主机块或网络传输 | [#62217](https://github.com/vllm-project/vllm/issues/62217)、[#50719](https://github.com/vllm-project/vllm/issues/50719) | 排除 HiSparse 和 PD 传输改动 | 现场无 HiSparse，回读在途为零 |

## 本地证据和适配

两路 4 卡独立 KV 池各约 1,406,690 token。B 在 14:41:32–15:05:32、A 在 15:10:10–15:34:10 期间出现相同现象。A 在 15:34:20 左右同样因客户端超时退出一条，另外两条正常完成，输出增加 193，取消增加 1，KV 归零。三个客户端均自行继续。GPU 空闲、后端连接无输出、回读完成且无新增读写、未发生抢占支持同一根因。现场没有队首块分配失败的直接记录，无法仅从占用率确定是哪一组 KV 页耗尽。

上游合并 e1f75835d62144258d05ea90d75dd466c0a74282 的关键逻辑适配到 0.17.2rc1.dev11545+gd523fb57c.d20261224 的四个模块。该构建使用 scheduler._request_remaining_blocks、manager 而非上游当前接口。上游 HiSparse 专用部分不适用于本部署。保留模板、模型、思考等级、TP4、副本数及 Mooncake。补丁源自 vLLM 项目，遵循 Apache-2.0。

原版及修复版在同一镜像运行 CPU 结构测试，块池和 coordinator 使用模拟对象。先验证滑窗实际持有 1 页、另有 12 页空占位时，3 页上限应预留 2 页。再验证 6 页中预留 3 页，另一请求回读 2 页但完整需要 5 页时应推迟；预留 1 页时恰好可进入。最后使用 64 token/页的简化模型，三条请求输入长为 723427、291579、413230，未命中尾部按 180、170、400 个整页和余量构造。原版放入 3 条，剩 415 页、还需 753 页；修复版放入 2 条，剩 6471 页、还需 352 页。该例展示预留缺口，不等同于现场精确页表或 GPU 实测。

## 应用与回退

在原始镜像中导出四个文件至本目录的 original/v1/core（保留 sched 子目录）。先检查哈希，再在空目录单独生成 patched，拒绝在源码不符的镜像上套用。

```bash
set -eu
(cd original && sha256sum -c ../sha256.before)
test ! -e patched
cp -a original patched
patch -d patched -p1 --fuzz=0 <kv75724.patch
(cd patched && sha256sum -c ../sha256.after)
for tree in original patched; do
  docker run --rm --network none --entrypoint python3 -e VLLM_TARGET_DEVICE=cpu \
    -v "$PWD:/check:ro" "$IMAGE" -B /check/regression.py "$tree"
done
export KV75724_DIR=$PWD/patched
```

进入上一级部署目录，双路网关使用 DUAL=1。维护标志 maintenance-node 内写入 nodeA 或 nodeB 即可停止该路新请求，指标继续按原路抓取。确认等待、运行、推理连接连续两次清零，保留原容器后单路启动。校验新容器四个文件哈希、健康状态、真实请求输出，再切下一路。两路完成后移除维护标志并恢复原并发。回退时先排空目标节点，停止并改名补丁容器，恢复原容器名后启动，重新核验。不要重置共享池。
