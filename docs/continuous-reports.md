# 独立持续测试报告

本分支自带 `tools/serving_reports.py` 和 `tools/serving_render_pdf.py`，从已产生的 Workflow 原始记录生成独立可读的 Markdown、HTML 和 PDF。Python 部分仅用标准库，运行于 Linux；PDF 使用环境中已有的 Chromium。报告程序只读测试证据，持续更新报告，不启动模型或占用 GPU。

## 接入 Workflow

在仓库根目录，将相应 `examples/report-day0.json` 或 `examples/report-best.json` 复制到本次外部任务合同目录。由执行 Agent 填写 `task_root`、实际 `run_dir`、模型名称及 Chromium 路径，并冻结配置。随后启动持续报告，再启动模型 Workflow：

```bash
python3 tools/serving_reports.py --config "$TASK_ROOT/contracts/report.json" --watch
```

去掉 `--watch` 可从已有结果生成一次快照。`kseo serving-report <run_dir>` 保留为简要运行摘要；本页命令负责完整 HTML/PDF。速度和稳定性结果直接复用已测原始材料，不因新增报告工具重复测试。

输出目录一级仅有各 Workflow 的 `.md`、`.html`、`.pdf`。所有 JSON、CSV、曲线、Chromium 日志、临时文档和历史生成过程在唯一 `_process/` 子目录。每个新完成 case、真实 Claude Code 子任务分别触发更新；首次启动汇总已有结果。Day0、Best 各有文件锁与独立登记，同一 Workflow 不允许两个实际写入进程。

## 原始数据与身份

`sources` 指向标准 `serving_v1` 运行目录，可以用 `scopes` 选择 `benchmark`、`stability`、`api`、`search`。来源有不同模型或负载身份时拒绝合并。正式性能只接受 `purpose=formal` 的运行；`synthetic`、`replay` 会被拒绝。历史有效矩阵与新版 API／稳定性可分开登记，逐点保留实际源码、GPU、配置标签和 raw 摘要。

额外历史材料可显式登记在 `measurements`（同一运行内的 `stability` 或 `diagnostic` 目录）及 `api_reports`（同一运行实际部署的机器可读验收记录）。API／真实客户端必须绑定当前部署；HTTP 通过标记不能替代五类真实客户端结果。客户端增量默认读取 `steps/api/clients/<case_id>/independent.json`，可用 `client_subdir` 指定实际相对位置。

报告只读重算请求数、Mean/P50/P90/P99、实际 token、缓存和吞吐，每轮重新核对 raw SHA256。统计核验不替代 HTTP/SSE、模型局部数值和服务稳定性独立 Validator。完整机器可读内容在每次生成的 `evidence.json` 与 `performance.csv`，包括逐点来源和实际部署绑定。

## 不同协议的独立诊断

通过`sources`接入的正式矩阵、搜索和稳定性继续要求相同模型与负载身份。需要同时呈现 Messages/completions 等独立诊断时，在 `measurements` 中显式设置 `kind: diagnostic` 与 `dataset_manifest`。该 manifest 必须是该任务声明的 `dataset_manifest` 或 `protocol_manifests` 之一，并由任务 `assets` 固定实际 SHA256；对应 payload 文件及逐请求 ID、输入计数、摘要、协议、源码、模型、负载和单一部署身份均要匹配。

```json
{
  "measurements": [
    {
      "run_dir": "runs/protocol-diagnostic",
      "kind": "diagnostic",
      "label": "同资源Messages诊断",
      "directory": "steps/integration/benchmark/messages/i65536-p80-c8",
      "dataset_manifest": "data/protocol-selected/messages/manifest.json"
    }
  ]
}
```

每个已完成诊断 case 显式登记一项；目录还未产生 summary 时先等待，完成后触发更新。两种协议分别使用自己的 manifest、实际请求分母及部署记录，即使标签相同也按负载和协议分组，速度列保持原参考格式。64K／128K诊断曲线使用独立资源文件，不与正式曲线混合。诊断不填补正式矩阵、1200稳定性或最终验收；不同模型仍拒绝合并。原来未声明独立 manifest 的额外材料继续遵循相同负载规则。

生成配对输入后，可用随分支提供的标准库预处理工具选择两个协议：

```bash
python3 examples/adapters/serving_select_protocol_data.py --source "$TASK_ROOT/data/protocol-pairs" --out "$TASK_ROOT/data/protocol-selected"
```

此步骤只提取已冻结的配对 payload，不修改模型 token，也不产生性能数据；输出目录存在时拒绝覆盖。Agent 应把两个 manifest 及 payload 摘要加入本次外部任务合同，再实际部署与测试。生成器、选取器及正式计时前的实际 `/tokenize` 核验见[Messages速度测试](messages-performance.md)。

## 不同负载的独立搜索批次

Best报告可用`search_cohorts`接入其他冻结负载的代表搜索，自动读取该运行的`search_state.json`，每个新完成case触发更新。原有`sources`的同负载限制不变；不同模型始终拒绝合并。同一运行的search不能同时在`sources`与`search_cohorts`重复登记；该运行需要保留正式矩阵时，在`sources.scopes`排除`search`。

```json
{
  "search_cohorts": [
    {
      "run_dir": "runs/best-messages-search",
      "label": "Messages同资源对照",
      "task_sha256": "<实际task.json文件的64位SHA256>"
    }
  ]
}
```

运行必须为`workflow=best`、`mode=measured`、`purpose=formal`、`acceptance_profile=serving_v1`。任务文件摘要由报告配置固定；state的合同摘要、run ID、任务assets中的manifest和search合同、候选平台摘要、payload文件和逐请求ID均独立核对。计时部署必须具有唯一measured凭据，GPU、镜像和有效配置与trial、候选平台一致。原始请求的run／合同／trial／候选／组号／case／部署身份共同关联冻结任务的源码、模型和负载；若原始请求另带这些字段也必须一致，不补写或改名原始数据。

Messages必须在负载和请求中声明`kseo_messages_v1`；原有serving_v1中未声明协议的负载和请求按`openai_completions_v1`处理；旧manifest的完整描述`OpenAI Completions, explicit actual chat-template token prompt`也仅映射到此标识，其他未知名称拒绝。请求数、固定输出、Mean/P50/P90/P99、缓存和吞吐仍从原始记录重算，失败或未完成trial保留状态。批次、协议、负载与组别分别出表及生成曲线，同名case不会覆盖正式矩阵。部署凭据、批次完整身份和失败状态保存在`evidence.json`。

这些搜索结果只作为代表性对照，不进入正式`report_measurements`、1200稳定性、最终API绑定或accepted判定；最终选定配置仍需完整验收。报告工具不发模型请求、不调整搜索合同或网关，HTTP/SSE独立Validator仍单独执行。

## 表格、曲线和 PDF

三组速度表列名、顺序和单位严格使用 `docs/report-speed-columns.json` 中的原参考合同。固定256数单独列示，缺失及不支持项留空。TTFT 10s、TPOT 50ms 只用于表内参考状态，不决定验收、候选选择或停止。

64K／128K 同时显示 TTFT、TPOT 的 Mean／P90 曲线，按实际来源、源码和 GPU 分线。前缀比例 0.8 显示为 80%，实际缓存命中率仍取后端 usage。不同配置不会被平均成一个结果。

HTML 有固定左侧章节导航、窄屏展开菜单、当前章节高亮与返回目录。长协议名、摘要等连续文本自动换行，避免窄屏横向溢出影响章节定位。PDF 有内部可点击目录、真实页码和分层书签；长表按打印分段重复完整表头，逐单元格核对分段前后内容一致。Chromium 用私有 CDP pipe，仅清理自己创建的浏览器进程。`tmp_dir` 需使用较短的任务内目录（模板为 `tmp`），避免 Unix socket 路径过长。

PDF 渲染失败时保留上次已交付文档及本次失败过程。当前转换器已用既有真实126速度点、1200稳定样本及完整 API／Claude 记录验证，另有原始篡改、跨模型、部署身份、逐case与并发写入反例。转换器验收不代表新的 GPU 测量或 Best 最终优化完成。

## 分析正文与部署建议

执行Agent可在每个report配置中声明任务内的UTF-8普通段落文件，分别进入第6章“瓶颈分析”和第7章“业务部署落地建议”：

```json
{
  "analysis_file": "notes/bottlenecks.md",
  "deployment_notes_file": "notes/deployment.md"
}
```

这两项均可省略或设为null；空文件不增加正文段落。已声明的文件必须存在且为UTF-8，路径解析后必须在task_root内；符号链接也按真实位置检查。内容按文字段落处理，嵌入HTML不会执行。分析应说明对应实测范围、对照、失败、权衡和未完成项，不用作者结论代替独立验证。

作者说明独立于模型运行合同与原始测量。每次生成将所读取的完整字节保存到该代_process目录的editorial子目录，evidence.json记录来源路径、SHA256和快照路径；原文件后续更新不会改变旧代证据。仅修改说明文件也会触发watch更新，同一轮请求不重复采集或计数。不同Workflow只读取各自report配置声明的说明。

说明文本不改变report_measurements、api_binding_sha256或accepted状态。最终模型验收仍要求完整原始证据，报告正文及全部PDF页另行审视。

## 最终验收绑定

测试过程中可持续生成报告。最终模型验收由独立 Validator 在完整合法矩阵、1200互异样本、API、真实 Claude 五类、独立复核、复现与清理全部完成后签发，不要求人工批准。其机器可读记录可通过 `acceptance_report` 与固定的 `acceptance_sha256` 输入。

外部验收记录须为 `kind=measured`、`status=COMPLETED`，全部 `acceptance_gates` 为真、`independent_audit.passed=true`，并给出与当前原始材料完全相等的 `report_measurements` 与 `api_binding_sha256`。这两个绑定值见生成过程的 `evidence.json`。报告程序仍独立检查完整合法矩阵、单个1200样本稳定性结果、11项核心 API 和同部署真实客户端五类，缺失或矛盾时保持未完成。外部通过标记不能填补缺失的实测结果。

模型验收状态与报告排版检查分别记账。交付前应实际检查全部 PDF 页及目录跳转；历史视觉检查不能沿用到后续变化的版面。

## 多实例的实际路由分布

完成代表搜索case后，可只读关联同一次计时部署的原样网关日志与逐请求raw：

```bash
python3 tools/serving_audit_routes.py \
  --run-dir "$TASK_ROOT/runs/best" \
  --out "$TASK_ROOT/report_by_zh/_process/routes-case-snapshot.json"
```

该工具核对冻结输入、候选平台、活动GPU、部署、重复组及请求ID，只计算推理请求的实例分布，排除同ID的分词调用和其他API压力请求。重复记录、未知实例、代理错误及身份不符会被拒绝；日志尚未写齐时输出PENDING_GATEWAY_LOG，不能当作通过。每次审计使用新的过程文件，保留先前快照。

实际分布可说明配置的实例是否承担了本次请求；它不直接代表GPU利用率，也不能单凭路由次数证明共享KV的收益。仍需结合同资源对照、实际缓存读取、存储加载证据及逐请求延迟。审计不发模型请求、不修改网关，不替代速度统计、API或最终部署验收。


来源总览的实际GPU数按采集来源身份汇总：普通运行及显式测量使用配置绑定的来源ID，独立搜索使用冻结cohort ID。候选/重复组的展示标签可以展开，同源码或同名的不同批次仍分别统计；没有已测case的失败批次保持空白，不借用邻批用卡数。此项只修正报告汇总，不改变原始计数、每GPU效率分母或服务运行配置。


## 第0章：上线结论

每份报告固定增加第0章，面向AI Coding平台组区分业务生产上线与Workflow技术验证。填写方法、逐项清单和JSON接入见[上线结论](launch-conclusion.md)；`launch_conclusion_file`与其他作者说明一样保存快照、摘要并触发增量更新，不改变原有原始测量和accepted绑定。未提供结论文件时仍显示完整第0章并保持证据不足。

## 可复制的空白模板

[报告模板](../templates/README.md)附带本Workflow的MD/HTML/PDF三件套与复制、填数、同步渲染命令。第0章、业务性能、固定列速度表、完整协议/Claude、稳定性、数据合理性和部署建议均已预留。采用手填路径时只编辑MD，每case核对原始数据后同步HTML/PDF；已有持续报告任务继续从原件自动生成，不能让两种方式并发覆盖同名文件。

固定输入长度、不同缓存命中率与并发的速度三表，逐列遵守`docs/report-speed-columns.json`，包括原文“每GPU总吞吐（tok/s）”；不能自行改列名、顺序或单位。HTML使用左侧固定章节目录，窄屏可展开；PDF使用左侧原生分层书签目录，导出时设置`PageMode=UseOutlines`请求默认展开，并保留页内可点击目录和真实页码。阅读器自身的显示偏好可能覆盖默认面板设置。
