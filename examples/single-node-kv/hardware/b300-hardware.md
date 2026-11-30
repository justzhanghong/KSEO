# B300单机规格与部署资源候选

2026-11-30收到用户提供的规格。以下记录的状态为**用户报告、未实机核验**，适用于单台服务器；不能据此认定待到位的全部服务器配置完全相同。结构化记录见[b300-reported.json](b300-reported.json)。

| 项目 | 已收到的信息 | 到位后核验 |
| --- | --- | --- |
| CPU | Intel 6767P ×2 | 实际型号、socket/core/thread、NUMA节点和内存分布 |
| 内存 | 4TB | TB/TiB口径、实际总字节数、MemAvailable、NUMA分布、模型加载峰值 |
| GPU | 8张；当前目标为B300 | 每卡型号/显存、GPU UUID、NVLink/NVSwitch及CPU/PCIe拓扑 |
| 本地盘 | 4×7.68T NVMe SSD | 若每盘按十进制TB计，标称合计30.72TB；实际可用量、RAID/文件系统、挂载点及带宽另测 |
| 网络 | 8×800Gbps CX8；用户补充RDMA为RoCEv2（Ethernet） | HCA/端口、GID类型/索引、IP/VLAN/MTU、实际协商速率、GPU/NUMA亲和及端到端带宽 |

CPU核心数、GPU显存和互联方式均不从型号或“8卡”推定为已经验证。网络标称速率算术合计为6400Gbps（6.4Tbps），不能当作单请求、单GPU、Mooncake或跨机有效带宽。NVMe标称总量也不能当作文件系统可用量。

## 4TB机器的初始内存候选

新增两套资源配置，保持现有单实例C64参考引擎与原生DSpark设置：

- [Dynamo＋vLLM＋Mooncake](../kimi-b300-4tb-dynamo-vllm.json)：原生Frontend 19180。
- [独立vLLM＋Mooncake对照](../kimi-b300-4tb-vllm.json)：活动实例原生API 19181。

| 预算项 | 初始候选 | 含义 |
| --- | --- | --- |
| Mooncake共享CPU池 | 2048GiB = 2TiB | 单个独立provider整池分配一次；每rank的global_segment_size仍为0 |
| 客户端缓冲 | 1GiB / 同时运行的GPU | 当前A/B各TP8串行，最多8GiB；增加并行GPU数需重新预算 |
| host预留 | 768GiB | 控制器的准入余量，供模型加载、CPU张量、进程、系统及其他缓冲使用；不是创建一个768GiB的内存池，也不保证覆盖实际峰值 |
| 当前预检下限 | 2824GiB | 2048＋8×1＋768，约3.032TB十进制；由实际MemAvailable检查 |

这是先验证功能和加载峰值的候选，不是最优池容量结论。4TB既可能按十进制标注，也可能采用二进制容量口径，部署使用实测字节数。正式启动前先核对主机和容器/cgroup可用内存上限、已有任务占用及权限；现有控制器的MemAvailable检查只覆盖主机，不替代容器限制核验。启动后持续记录provider分配、page cache、pinned memory、两份权重加载峰值和NUMA压力。原始InferenceX C64的SimpleCPUOffload预算约2.999TB、按rank独占，不能据此直接分配同量共享池或宣称相同命中性能。

若当前候选不足以保障加载和稳定性，记录失败原因及原件，依据实测预算新建候选、重新prepare。若有稳定余量，再逐档扩大共享池并测实际命中、TTFT/TPOT和Store GET开销；不把多余RAM全部预分配，也不覆盖已冻结配置。通用64GiB池模板继续作为流程对照。

## CX8、NUMA与本地盘的使用边界

用户已明确RDMA网络为RoCEv2，跨机vLLM／Mooncake路径据此准备；这是用户报告，尚未实测。当前单机准备脚本使用独立Docker bridge和TCP；正式跨机RoCEv2部署需核对各端口的GID v2类型/索引、IP/VLAN/MTU、驱动/固件、PFC/ECN等网络配置、端到端可达性及容器原生设备访问，再按实测GPU—NIC—NUMA映射选择HCA与绑定。GID索引、网卡名及网络参数不预先写死。原始参考中的EFA及其他机器的mlx5编号不直接套用；需要RDMA配置时另行冻结原生部署，不修改Attention/MoE或任务分发网关。

双socket与4TB容量不能替代内存带宽和NUMA验证。根据实际GPU/NIC归属测试provider内存放置和传输，记录跨socket流量；不提前写死NUMA节点、CPU核心列表或“每GPU一张网卡”的映射。

NVMe可在实际挂载点和容量核验后承载本地模型快照、镜像层及任务材料；确认已有数据归属后使用。当前不格式化磁盘、不假设RAID、不新增SSD KV层。日志仍按日期、秒级时间和UUID隔离，统一归入任务根目录。

## 机器到位后的采集与冻结

所有命令在用户要求实际部署后执行，输出保存到`$TASK_ROOT/hardware/`。以下为只读采集示例；工具缺失或权限不足也保存错误和退出码，未知项继续标记待确认。

```bash
mkdir -p "$TASK_ROOT/hardware"
lscpu > "$TASK_ROOT/hardware/lscpu.txt" 2>&1
cat /proc/meminfo > "$TASK_ROOT/hardware/meminfo.txt"
numactl --hardware > "$TASK_ROOT/hardware/numa.txt" 2>&1
nvidia-smi -q > "$TASK_ROOT/hardware/nvidia-smi-q.txt" 2>&1
nvidia-smi topo -m > "$TASK_ROOT/hardware/gpu-topology.txt" 2>&1
lsblk -b -o NAME,TYPE,SIZE,FSTYPE,MOUNTPOINTS > "$TASK_ROOT/hardware/lsblk.txt" 2>&1
ip -brief link > "$TASK_ROOT/hardware/ip-link.txt" 2>&1
rdma link show > "$TASK_ROOT/hardware/rdma-link.txt" 2>&1
ibv_devinfo > "$TASK_ROOT/hardware/ibv-devinfo.txt" 2>&1
```

逐个实际端口补采链路速率、网口/HCA/NUMA映射及软件版本，并在选定运行容器内核对cgroup内存上限与可见设备。通过容量、身份、镜像及原生能力检查后，使用所选4TB配置重新prepare；多机情况下每台分别采集，冻结全体成员和CPU池归属。当前未进行硬件采集、镜像构建、模型部署或任何推理压测。

## 预计数量与昼夜资源交还

总预算5台，当前可用恢复为5台，按[昼夜联动策略](../elastic/README.md)运行5↔1台。上表为收到的单机规格，各台实测身份仍需分别采集；按每机2TiB候选，日/夜名义池容量为10TiB/2TiB。退役4台上的本任务vLLM和CPU provider均退出，GPU、RSS/锁页内存、segment、端口及辅助进程核验释放后再交还，避免影响其他用户实验。原单机保留池诊断流程不等同于资源交还。
