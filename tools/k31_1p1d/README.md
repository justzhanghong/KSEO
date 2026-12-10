# B300 Kimi K3.1 1P1D 实验窗口

在已有生产 2P2D 上临时释放一组 P/D，用独立入口启动实验，结束后恢复原生产容器。默认一次性窗口为北京时间当晚 **22:00 开始摘流，次日 07:00 前恢复并验收**。

| 用途 | Prefill | Decode |
| --- | --- | --- |
| 摘除后用于实验 | **P002** | **D004** |
| 留守生产并提供 Mooncake KV 存储 | **P003** | **D005** |

P003 是控制节点，D005 是 Nginx 入口节点。生产在窗口内保持服务。回切后 P002 和 D004 仍使用共享池，容量为零的 Mooncake 客户端不注册本地存储。生产共享池的 RDMA segment 全部留在 P003 和 D005。

## 首次准备

在 B300 003 安装此目录，Python 需为 3.10 或以上。将 `site.example.json` 复制成 `site.local.json`，填写现场 IPv4、生产命名空间、Nginx 配置、受控目录和模型资产。配置中使用绝对路径。`experiment_plan` 可以指向本目录的 `lab-plan.example.json`，它提供 C640 纯文本实验配置，运行 ID、地址、挂载目录按现场配置渲染。核验 runtime、主模型、DSpark 草稿及 Frontend 补丁哈希。源码和示例配置可共享，现场 JSON、状态、凭据与结果由运维环境保管。

每个节点的 `transport` 是接受标准输入 Bash 脚本的命令数组。003 使用本地 Bash，其余节点通过运维已经配置的 SSH 主机、身份与权限访问。调用由 003 发起，需能在目标节点执行 Docker、systemd、Nginx 及只读指标检查。无人值守的 `schedule` 需使用 systemd 启动环境可用的非交互 SSH 身份，建立连接时核验主机密钥。实际变更命令在 003 以具备生产运维权限的身份执行。

```bash
python3 window.py --site site.example.json --date 2026-12-10 plan
python3 window.py --date 2026-12-10 check
```

`plan` 只打印状态和窗口。`check` 会写入本轮私有预检文件，读取节点身份、运行容器、入口、RDMA、镜像和 KV 池，并检查实验端口。它不摘流或启动任何模型。预检发现生产池还有 P002、D004 或未知地址的 segment 时，先用现场版本的 Mooncake 在线扩容，把旧 KV 分批复制到留守池，验证读回并等待读服务和副本排空后摘除旧存储，再重跑 `check`。留守池的最小 segment 数按现场设置。

## 执行

排定一晚的自动流程。实验命令运行在 P002，命令和脚本路径均按 P002 的环境解析。

```bash
python3 window.py --date 2026-12-10 schedule -- /bin/bash /path/on/p002/experiment.sh
python3 window.py --date 2026-12-10 status
```

若只想逐步执行，在窗口内使用：

```bash
python3 window.py --date 2026-12-10 isolate
python3 window.py --date 2026-12-10 start
python3 window.py --date 2026-12-10 exec -- /bin/bash /path/on/p002/experiment.sh
python3 window.py --date 2026-12-10 restore
```

`run -- 命令` 在已开始的窗口中立即执行完整流程，命令结束或失败就回切。`schedule` 触发同一入口。省略实验命令时保持独立实验服务至 06:25。`exec` 向任务提供 `KSEO_EXPERIMENT_URL=http://127.0.0.1:27680` 和独立的 `KSEO_RESULTS_DIR`，工作目录与输出日志均位于 P002 的本轮 `results/`。请让压测客户端连这个入口，将负载、命令和结果写在此目录。每晚默认运行 ID 按隔离开始日期生成，跨零点仍用该日期，必要时用 `--id` 区分新一轮。

## 生产保护与回切证据

- Nginx 以 25%、60%、100% 分段把新请求定向到留守 P/D，保持旧 Nginx worker 进程服务已接受的请求。跨最终 reload 的 SSE 必须返回完整 usage 与终止帧。
- 等待旧 Nginx worker 世代退出，两台拟摘除角色的在途、Running、Waiting 归零，新增请求、NIXL 传输和失败计数连续稳定，然后按实例及 etcd 修订号摘除发现。原容器逐台接收无强杀超时的 SIGTERM，逐台校验留守 P/D。隔离后须观察到两个留守角色真实业务计数增长。
- 实验使用独立 Dynamo namespace、etcd、NATS、Mooncake、NIXL 和本地入口，只启动本轮标记的容器。普通长文本 SSE 与 NIXL 实测通过后允许运行实验命令。真工具调用可另行在实验入口验收。
- 06:25 停实验负载，06:28 由摘除节点独立启动恢复，06:30 有 003 上的回切保障，07:00 前验收。恢复原 P002、D004 容器并核对四角色发现、真实业务计数、两台 Decode 的 NIXL、正式入口 SSE、KV 物理归属和资源释放。若回切遇到异常，`status` 显示活动状态，修复现场依赖后沿用原日期和 ID 重试 `restore`。恢复通过后才解除本轮定时保障。
- 状态和验收证据在 003 的 `controller_state/<运行ID>/`。其中 `inflight.json`、`production-real-traffic.json`、`experiment-ready.json`、`restoration.json` 分别记录摘流、真实流量、实验服务和回切。两侧实验结果与生产保护证据按运行 ID 查找。

## 离线检查

```bash
python3 -B -m unittest discover -s tests -v
python3 -B tools/k31_1p1d/window.py --site tools/k31_1p1d/site.example.json --date 2026-12-10 plan
```
