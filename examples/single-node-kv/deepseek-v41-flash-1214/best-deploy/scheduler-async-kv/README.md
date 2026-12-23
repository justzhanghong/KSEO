# Decode 异步 KV 加载准入

本目录固定 vLLM PR #65319 的源码增量与调度观测。实际 Engine 为 vLLM 0.33.0，镜像身份及原始、修改后模块 SHA 见 `manifest.json`。

在与 manifest 匹配的源文件副本应用上游 patch 中的 `vllm/` 源码变更。对 upstream Scheduler 执行 `patch_scheduler_async.py`，并使用本实验 `diagnostics/mfu_shapes.py` 作为 `kseo_mfu_shapes.py`。五个模块按 manifest 校验 SHA 后仅挂载到 Decode 实例，增加 `--max-num-inflight-kv-loads 24`，其余保持父配置。`test_kseo_mixed_async_admission.py` 放入 v0.33.0 上游 `tests/v1/kv_connector/unit/` 并应用 PR 的 remote prefill lifecycle 与 utils 测试变更。实际匹配镜像内的隔离 CPU 检查通过 baseline 103 项、backport 111 项、观测版 111 项。

该候选还需在独占 GPU 环境完成 NIXL、Mooncake 完整块回读、DSpark、错误/取消回收以及 SLO 自身边界性能验证。重点统计异步、普通与持块队列的 cap 阻塞、满 slots 启动的实际加载、物理 KV 峰值和抢占，再依据证据决定是否调整 cap。
