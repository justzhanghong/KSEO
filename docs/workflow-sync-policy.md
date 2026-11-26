# 工作流持续同步约定

Day0和Best分别在day0_deploy、best_deploy维护。每次workflow代码或配置更新后先执行CPU合同测试和三个README示例，再普通提交并push；禁止force。开发版本明确标记未完成最终技术验收，不登记已通过经验。真实API、性能case、1200样本、复现与独立审核逐步完成后另行形成验收提交。

部署优先使用官方vLLM、Triton与原生PD/KV connector，尽量不做模型适配、不改Attention/MoE核心算子。网关和API协议层满足metrics、Messages、缓存usage及TTFT/ITL/TPOT验收。测试日志和中间结果集中保存；持续HTML/PDF报告每完成一个case更新一次，未要求项目留空。

## 持续测试报告目录

Day0和Best各维护一份Markdown、HTML和PDF测试报告；每完成一个case就更新相应同名文档。报告放在运行根目录的`report_by_zh/`，该目录一级仅保留`.html`、`.pdf`、`.md`；CSV、JSON、图表、截图、渲染缓存、检查记录、日志和临时写入统一放在唯一的`_process/`子目录。更新时修正相对链接，缺失或未要求的结果留空。短case完成可先更新测量值，完整API、独立复核和清理尚未结束时不能标记整项通过。

HTML保留桌面与移动章节导航，PDF保留可点击目录、真实页码和书签；版式检查与模型服务最终技术验收分别记录。
