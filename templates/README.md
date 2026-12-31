# 可复制的Day0上线报告模板

所有速度测试统一按请求算术平均值判定。平均 TTFT ≤ 10 秒且平均 TPOT ≤ 50 毫秒，两项均需有效，比较使用未舍入值。每条成功请求等权，输出不足 2 token 的请求只计 TTFT，另报排除数。窗口内发起、窗口后完成的请求参与延迟统计。吞吐按各负载约定的计时窗口统计。错误、命中偏差与样本完整性另行核验。


本目录的[day0模板](day0/report-template.md)提供Markdown、[HTML](day0/report-template.html)、[PDF](day0/report-template.pdf)三件套。它沿用既有测试报告的第0章及第1–7章结构，模型、硬件与实测结果留空，适用于后续任意模型。复制模板后填当前数据，不复制历史Qwen的数值或通过结论。

## 复制并填写

在仓库根目录执行，TASK_ROOT为本次固定任务目录；工具仅复制文档，不发请求、不启动模型。目标存在时拒绝覆盖；每个case更新同一份已复制报告，不重复copy。

```bash
python3 tools/report_template.py copy --workflow day0 --task-root "$TASK_ROOT"
```

产物为`$TASK_ROOT/report_by_zh/day0-test-report.md/html/pdf`。以MD为唯一编辑源：替换模型、日期、实际配置和已测数据，未测、未要求的数值留空。每个完成case立即更新，核对原始结果后同步生成HTML/PDF：

```bash
python3 tools/report_template.py render --task-root "$TASK_ROOT" \
  --md "$TASK_ROOT/report_by_zh/day0-test-report.md" \
  --chrome /usr/bin/google-chrome --ipc-dir "$TASK_ROOT/tmp"
```

Python仅用标准库；PDF需本机已有Chromium。IPC目录须在任务内且路径足够短，渲染器超长时会明确报错。支持模板所用的二至四级标题、普通段落、表格和围栏代码块，内容中的HTML转义显示；这不是完整Markdown排版引擎。速度表会检查固定列名、顺序和单位，单元格内竖线写为`&#124;`。

HTML/PDF从同一MD生成，HTML带桌面/窄屏章节导航，PDF保留可点击目录、实际页码与分层书签。过程快照、旧HTML/PDF、Chromium日志与来源摘要统一写到`report_by_zh/_process/templates/日期_秒_UUID/`，一级目录仅保留三种文档。PDF渲染失败时保留此前交付，已修改MD仍作为待重新渲染的源。

## 填数后优先检查

1. 核对同一模型、镜像、源码、部署、GPU与负载身份；历史结果按实际来源单列，不拼同一均值或迁移通过状态。
2. 计划=已发送+未发送；已发送按成功、失败、拒绝、取消互斥分类。普通429不豁免，原预算超限须核对完整输入、原输出/思考预算与错误体；取消不算生成成功。
3. 逐请求TTFT不大于E2E；TPOT按实际输出计算，输出不足2留空；SSE chunk间隔不冒充ITL。单位、分位算法、有效样本与排空范围一致；平均值按请求算术平均计算。
4. 实际命中按token加权，目标80%/95%不冒充实际；清全层缓存与预热原件独立。吞吐来自同一真实窗口，GPU分母覆盖实际全部成员，缓存输入不重复计数。
5. 原速度三表列固定；100000/768业务六case不借用256输出矩阵。Day0有限单轮样本为3×入口并发；1200和三小时另行核对。分桶样本<100不报尾部分位。
6. execution_completed、coverage_complete、业务结论与平台签字分别核对。模板复制或渲染成功不提供通过证据；每表解释异常、条件及限制。
7. Best优化期输入≤100000；最终稳定后补1200/三小时/更长输入。最终曲线每点20分钟、全层冷缓存、一并发一轮、粗到细二分至相邻整数；横轴1/Mean(E2E/实际输出)，不取平均 TPOT倒数。
8. 填写后检查全部PDF页、目录/书签和HTML桌面/窄屏导航；数值保留原始精度，展示两位小数，整数、版本和命令不补小数。

模板没有自动判断实测数值的真伪。优先复用独立`kseo serving-audit`、业务审计、回放/标准负载审计及[持续报告工具](../docs/continuous-reports.md)从原件重算；手填说明不能替代原始证据。已接自动持续报告的任务继续由其生成三件套，勿与本MD渲染路径同时写同名报告。Day0无需公开基准或新部署复现。

Day0模板1.4节记录[主要阶段耗时](../docs/day0-stage-timing.md)。实际阶段用`tools/day0_stage_timing.py start/finish/reuse`追加起止和原件，再用`report --task-root ... --report-md ...`更新该小节，之后同步渲染HTML／PDF。下载完成→真正成功部署单列；分钟四舍五入，短于一分钟显示<1，复用／未知留空，不补0。并行阶段和跨度行不能相加，阶段时长不代替900／10800秒负载窗口。

固定输入长度、不同缓存命中率与并发的速度三表，逐列遵守`docs/report-speed-columns.json`，包括原文“每GPU总吞吐（tok/s）”；不能自行改列名、顺序或单位。HTML使用左侧固定章节目录，窄屏可展开；PDF使用左侧原生分层书签目录，导出时设置`PageMode=UseOutlines`请求默认展开，并保留页内可点击目录和真实页码。阅读器自身的显示偏好可能覆盖默认面板设置。
