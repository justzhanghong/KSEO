# AgentX完整依赖图与正式曲线负载范围

完整归档保留393条trace、98827个模型请求，构建110760个节点及122612条依赖边。独立validator重新读取原始匿名trace，核对输入和原输出预算、上下文父子归属及LCP、实际重叠时序、spawn／join、后台分支和所有等待间隔。源图中274处同流重叠不被强制串行；692条有上下文证据的父子关系保留真实归属。

正式Qwen 256K负载选用**全部215条完整合法trace、14436个请求**：每条trace的每个请求都必须原输出为正且完整输入＋原输出≤262144。不按性能选择，不截断输入／输出，不把out=0改成1。其余178条trace共84391请求排除，其中54530条请求单独看预算合法，但随整条不完整流程排除，以免改造原Agent拓扑。全部源图仍在graphs目录中，不声称正式测量覆盖完整98827请求。

数据是匿名hash块驱动的合成token-ID性能负载，不包含原提示正文，也不证明原任务语义完成。实际payload依赖相邻final-curve-target-recipe-v1和final-curve-target-token-pool-v1。上下文归属与完成依赖分别保存：仍在生成的祖先输入可成为子分支的上下文来源，不凭归属关系虚构“等待祖先响应结束”的依赖。

源字段out是源请求实际记录的输出长度；本合成性能负载将它固定为目标max_tokens并使用ignore_eos。源请求原始max_tokens未提供，因此文中的“原输出预算”只指未裁剪的源out基准，不声称恢复了源API最大输出参数。

## 时序与运行

DAG以实际完成时间加源记录的end-to-start间隔释放后继，不再重复加入原模型API耗时。相同开始时刻保持无序，重叠区间不增加完成依赖；保留工具等待，不预热、不裁剪等待间隔。根并发指活跃完整Agent树，包含后台后代，HTTP／后端并发分别观测。

数据含很长的工具／客户端等待。CPU虚拟时钟完整执行215条流程和14436请求，只验证调度；最长虚拟跨度约592287.57秒，绝不称为同等实机稳定性。正式点固定1200秒，只报告当点实际覆盖；截止后禁止新增HTTP和新树，仅排空已在途请求。源模板按预冻结种子顺序循环，根完成即补充新实例；点内普通复用照实计量，点前必须清空全部被测KV层。

## 纯CPU重建

从仓库根目录执行，TASK_ROOT为任务绝对目录。依赖仅Python标准库。生成目录必须为新目录；不启动模型或GPU。

```bash
python3 data/final-curve-agent-dag-v1/reproduce_graphs.py \
  --catalog-root data/final-curve-agent-dag-v1/catalog \
  --source-root data/final-curve-source-frozen-v1 \
  --target-recipe data/final-curve-target-recipe-v1/recipe.json \
  --out "$TASK_ROOT/dag-reproduced"
```

393个graph压缩字节及policy SHA已实际复现一致。生成manifest的编译器SHA和运行耗时会记录本次事实，不能拿旧manifest的独立证明重标新生成结果。catalog保存冻结的流划分、真实fork归属及各自证据；上游源码身份记录在其manifest，数据来自本次提供的AgentX源归档。

独立复核使用外部冻结合同，必须锁定validator源码SHA及原始资产SHA；合同放在任务目录，不由候选修改。对本次交付数据执行的示例如下，路径由合同提供：

```bash
python3 data/final-curve-agent-dag-v1/validate_graphs.py \
  --dataset-root data/final-curve-agent-dag-v1 \
  --source-root data/final-curve-source-frozen-v1 \
  --forks data/final-curve-agent-dag-v1/catalog/forks/forks.jsonl.gz \
  --contract "$TASK_ROOT/contracts/agentx-dag-audit.json" \
  --out "$TASK_ROOT/reports/agentx-dag-audit.json"
```

manifest里的PENDING表示生成器不自行签发独立验收；以匹配同一manifest SHA的independent_audit.json为准。该证明只覆盖CPU数据与DAG。端点资格、物理全层冷缓存、正式窗口、原始SSE与资源独立审计另行完成；当前不据CPU结果宣称正式曲线或生产容量通过。
