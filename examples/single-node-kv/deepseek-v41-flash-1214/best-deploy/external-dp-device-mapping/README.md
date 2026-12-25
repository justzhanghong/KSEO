# 外部 DP 设备映射候选补丁

适用于同一物理 GPU 节点上 TP1 外部 DP 的明确实验候选。对源文件及镜像身份校验后，将补丁应用到 vLLM config/parallel.py 的候选专用副本，运行语法和覆盖正负例的 CPU 检查，通过只读挂载启用。每 rank 的 KSEO_EXTERNAL_DP_DEVICE_INDEX 必须等于其 DP rank。所有 rank 挂载本实验全部 GPU，CUDA 逻辑设备保持同一顺序。共享 IPC、统一 NCCL_HOSTID、共享 PID 命名空间，并将该候选专属临时目录映射到同一容器路径，以支持 Engram 的对称内存 socket 交换。除启用该实验环境变量外，原设备选择行为不变。

实际 GPU 绑定、模型加载、API、共享 KV 复用及同口径 AgentX 正式验证是完整服务验收所必需。当前记录已通过独立通信及对称内存跨 rank 读取微基准，完整模型资格待验证。
