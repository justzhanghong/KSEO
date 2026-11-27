# Qwen目标token池：最终曲线的数据准备材料

基于KSEO72K基础数据，用本模型官方tokenizer生成82051个普通token ID，包含74种不同ID；没有special token被移除。另提供256个普通词表标识符：先保留源池中的不同ID，再从模型embedding范围内的非special词表补足。标识符与正文token池分开，不能把74种源ID写成256种。

manifest固定模型、六个tokenizer/config文件SHA及Transformers5.22.2／tokenizers0.23.3身份；independent_audit.json为另一个CPU进程重新分词并逐ID核对的结果。token_pool.json的SHA为`ace05524ac883e2aa6e2253ffdfd73424bf169554537f4f0d776d6c050be2999`，364854字节。

这只是普通token池，不是目标trace payload、主子Agent执行图、原业务正文或模型实测。393条匿名源trace完整保存在[源归档](../final-curve-source-frozen-v1/README.md)。hash块到目标输入的映射、会话拓扑、预算与排除规则、独立执行审计仍待完成；本池CPU核对通过不代表最终曲线已经完成。使用前需与最终模型的tokenizer/config身份逐项匹配。

以下示例在目标tokenizer所在的独立CPU环境运行；MODEL_DIR与TASK_ROOT由外部环境注入。默认源文件来自本仓库，也可用KSEO_SOURCE_FILE显式注入同SHA文件。只重现token_pool.json，不发送模型请求，不初始化模型，不安装或修改推理环境，输出必须是新目录。

```bash
python3 - <<'PY'
from pathlib import Path
import hashlib,json,os
from transformers import AutoTokenizer
model=Path(os.environ['MODEL_DIR'])
source=Path(os.environ.get('KSEO_SOURCE_FILE','src/kseo/data/datasets/long-context-history/prompt-72029-historical.json'))
assert hashlib.sha256(source.read_bytes()).hexdigest()=='331f18783c2d1a0616fcd78c40265e367ba9565ebf911d501d3f419dd9d5de14'
t=AutoTokenizer.from_pretrained(str(model),local_files_only=True,trust_remote_code=False)
ids=t.encode(json.loads(source.read_text())['messages'][0]['content'],add_special_tokens=False)
special=set(t.all_special_ids);valid=set(t.get_vocab().values());size=json.loads((model/'config.json').read_text())['text_config']['vocab_size']
pool=[x for x in ids if x not in special];alphabet=list(dict.fromkeys(pool))[:256]
alphabet += [x for x in sorted(valid-special) if 0<=x<size and x not in alphabet][:256-len(alphabet)]
assert len(pool)==82051 and len(set(pool))==74 and len(set(alphabet))==256
assert all(x in valid and x not in special and 0<=x<size for x in pool+alphabet)
content=(json.dumps(dict(schema='target_ordinary_token_pool_v1',token_ids=pool,alphabet=alphabet),separators=(',',':'))+'\n').encode()
assert hashlib.sha256(content).hexdigest()=='ace05524ac883e2aa6e2253ffdfd73424bf169554537f4f0d776d6c050be2999'
output=Path(os.environ['TASK_ROOT'])/'data/agentx-token-pool-reproduction-v1/token_pool.json'
output.parent.mkdir(parents=True,exist_ok=False)
with output.open('xb') as stream:stream.write(content);stream.flush();os.fsync(stream.fileno())
print('passed:',len(pool),'ordinary IDs,',len(alphabet),'identifier symbols')
PY
```

正式Best曲线在最佳配置选定并稳定后执行：每并发一轮1200秒，开始前清空全部自有KV层并独立证明，禁止业务预热。最大步长预先冻结，先粗扫再32／16／8／4细化，最小4，复用有效点。CPU池核对不提供SLO、缓存传输或GPU性能信用。
