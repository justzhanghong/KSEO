# Best最终曲线的完整匿名源trace

完整保存给定AgentX数据集的393条trace、98827个模型请求及1697个显式子Agent标记。393个gzip分片内是原JSONL逐行原字节，按manifest顺序解压拼接后SHA256为`29b6a19e751ff5230771519aab755f80a0f43a4ba9cf96b72d3a6a437ec99276`，原文件1847151435字节。逐请求长度、时序和原层级位置另在request_metadata.jsonl.gz；独立源数据字节／metadata核验见source_integrity_audit.json。

来源为[semianalysisai/cc-traces-weka-062126](https://huggingface.co/datasets/semianalysisai/cc-traces-weka-062126)的给定本地快照。源README标注Apache-2.0，构建日期2026-06-21；许可文本及来源摘要随数据附带。源内容是64-token hash块、长度与时序等匿名信息，没有原始prompt正文。hash编号以单条trace为作用域，跨trace相同编号不能解释为共享内容。

当前仅通过源字节和元数据核验，`target_tokenizer_counts_verified=false`。源in是hash块数乘64，不能当作Qwen tokenizer的实际输入证明；还需完成目标payload、模板／原生ID映射、主子Agent拓扑、预算、实际usage和独立审计。最终性能测试在最佳配置选定并稳定后执行。

源画像有29832条输入加记录输出超过262144；41条记录输出为0，1条为1。按“源输入加记录输出不超过262144且记录输出为正”计算，仅215条整trace、14436个请求满足整条候选条件；这只是前期预算画像，没有据此选定子集，全部393条原件仍保留。最终选择、超限拒绝、零输出映射及排除计数须随目标数据合同明确，不截断上下文或缩短输出后冒充原数据覆盖。

在仓库根目录执行以下CPU示例，可将原始JSONL恢复到外部TASK_ROOT。目标文件须尚不存在，所有中间结果保留在TASK_ROOT内：

```bash
python3 - <<'PY'
from pathlib import Path
import gzip, hashlib, json, os
root = Path('data/final-curve-source-frozen-v1').resolve()
manifest = json.loads((root / 'manifest.json').read_text())
target = Path(os.environ['TASK_ROOT']) / 'data/agentx-source/traces.jsonl'
target.parent.mkdir(parents=True, exist_ok=True)
whole = hashlib.sha256()
total = 0
with target.open('xb') as output:
    for shard in manifest['traces']:
        path = (root / shard['file']).resolve()
        assert path.is_relative_to(root)
        assert hashlib.sha256(path.read_bytes()).hexdigest() == shard['sha256']
        with gzip.open(path, 'rb') as source:
            while block := source.read(1048576):
                output.write(block)
                whole.update(block)
                total += len(block)
    output.flush()
    os.fsync(output.fileno())
assert whole.hexdigest() == manifest['source_sha256']
assert total == manifest['source_bytes']
print('passed:', whole.hexdigest(), len(manifest['traces']), 'traces')
PY
```

该示例恢复源文件，模型服务与GPU测试信用仍需各自的实测证据。最终曲线每并发一轮固定20分钟，逐点全层冷缓存；最大步长预冻结，先粗扫后按32/16/8/4细化，最小4，复用已有有效点。
