# KSEO 工程约定

- 用户说明、CLI 帮助、报告和经验卡优先使用中文；专业名词和代码标识保持英文。
- 禁止使用 brainstorming、planning-with-files、grilling 和 grill-me skill。
- Python 运行时仅依赖标准库，支持 Python 3.10 及以上。
- 任务合同和 Validator 独立于候选源码，不能由优化候选修改。
- synthetic、replay 与 measured 结果严格区分；禁止把示例或历史回放称为新实测收益。
- 源码、镜像、配置和负载身份必须进入实验记录。未知身份不能默认为验证通过。
- credentials 只通过环境或外部配置注入，不提交内部地址、账号、原始运维日志或模型权重。
- 提交前运行 `PYTHONPATH=src python3 -m unittest discover -s tests -v` 和 README 中的 CPU 示例。
- 不为测试启动真实模型或占用 GPU；真实运行需要明确提供 adapter 和任务合同。

- 后续Workflow按交付要求逐项落实执行步骤、冻结合同、证据、报告字段和验收状态；新交付接入business_contract_asset与独立业务验收。优先完成Day0，资源独立可用时并行Best。已有有效速度保持来源，新增要求补对应验证；技术完成、生产验收和平台审批分别记账。

- Day0先完成上线结论依赖测试。Best优化实际完整输入≤100000；1200、3小时和更长输入留最终稳定配置。最终曲线每并发一轮固定20分钟，逐点全层冷缓存；按预冻结最大步长粗扫后细化至4，禁止更小步长及重复有效点；P90 TTFT≤10s、P90 TPOT≤50ms，横轴按完整E2E/实际输出的P90再求倒数。

- 当前DSEO/BSEO业务合同优先于历史模型经验。完整输入加原输出预算越过原生上下文时明确拒绝，不缩短max_tokens或thinking预算；独立读取错误体，普通400不能当作预期超限。仅修改模型服务层，任务分发网关和官方Attention/MoE不改。

- Best优化期API也按完整输入≤100000执行；Messages使用实际服务count_tokens，完整ID含独立前缀。优化scope明确延后原生输入边界；Day0和最终稳定配置必须full scope，不能缩小原生上下文或裁剪预算。

- 三小时回放的execution_completed、coverage_complete和业务验收分别记账；完整数据/父部署/full API原始证明均需冻结。采集器退出0不得直接发稳定性通过，必须有独立whole-run原生/资源与逐小时审计。

- 后续测试先复制templates下本Workflow的MD/HTML/PDF模板，沿用第0章及固定速度列，以MD或既有结构化原件作唯一内容源同步三件套；每case重点核对身份、样本分母、计时单位、实际输出/命中、窗口、GPU及历史可比性。未测留空，模板/渲染成功不算实测或验收通过，过程材料放report_by_zh/_process。

- 固定输入/缓存/并发结果三表列名、顺序和单位逐字按当前参考合同，末列为“每GPU总吞吐（tok/s）”；实际数值仍按真实窗口及实际GPU数归一化。HTML必须有可点击左侧目录；PDF必须有完整分层书签并设置PageMode=UseOutlines请求打开左侧目录，不能仅提供正文目录页。更新模板及持续报告渲染器后验证实际PDF元数据和跳转。
