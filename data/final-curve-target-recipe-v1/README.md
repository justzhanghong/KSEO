# Qwen目标token配方及全部请求描述

本目录是CPU数据准备：完整保留393条匿名源trace中98827个模型请求的地址、源长度、原输出预算、64-token块几何及原生预算标记。输入均满足`in = 64 × hash_ids数量`，hash ID均为local scope且可用unsigned64表示。原始匿名块数据见相邻`final-curve-source-frozen-v1`，目标普通ID池见`final-curve-target-token-pool-v1`；两者SHA在recipe.json中冻结。

源数据没有原始提示正文。我们将源in用作合成输入的目标ID数量，不把原模型usage称为Qwen正文分词结果。每个块由16个摘要标识ID、10个可逆命名空间／hash标识ID和38个KSEO72K基础池ID组成，得到64个普通Qwen ID；同一trace相同hash得到相同完整块，不同key的可逆段保证完整块不同。所有材料都来自已核验词表范围内的普通ID。原输出预算原样保留，超过262144的请求和out=0仅标记，禁止截断或偷偷改成1。

这是显式ID的匿名合成性能负载配方，不保留原提示语义。21B级完整输入不展开存盘；请求索引定位回原trace，执行adapter可按配方惰性构造。索引中的预算标记不是最终过滤政策，也不是本模型已接受全部请求的证明。完整Agent／子Agent DAG、零输出处理、原生预算排除／覆盖政策、所选部署的端点资格及固定1200秒调度仍须另行冻结；当前不能启动正式曲线或签发GPU性能／SLO结论。

## 纯CPU复现

在本分支根目录设置REPO_ROOT和本任务绝对TASK_ROOT。示例不启动模型、不用GPU、不发送网络请求；重新生成全部请求索引并核对原始压缩字节SHA，同时构造每条trace前两个请求的示例ID并检查全部不同块的长度及可逆身份。输出必须是新文件。

```bash
REPO_ROOT="$PWD" TASK_ROOT="/absolute/path/to/task" python3 - <<'PY'
from pathlib import Path
import gzip,hashlib,json,os

repo=Path(os.environ['REPO_ROOT']).resolve()
task_root=Path(os.environ['TASK_ROOT']);assert task_root.is_absolute()
out=task_root/'request_geometry.jsonl.gz';out.parent.mkdir(parents=True,exist_ok=True);assert not out.exists()
source=repo/'data/final-curve-source-frozen-v1'
pool_root=repo/'data/final-curve-target-token-pool-v1'
recipe_root=repo/'data/final-curve-target-recipe-v1'
read=lambda p:json.loads(p.read_text())
sha=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
recipe=read(recipe_root/'recipe.json')
assert sha(source/'manifest.json')==recipe['source_manifest_sha256']
assert sha(pool_root/'token_pool.json')==recipe['token_pool_sha256']
manifest=read(source/'manifest.json');pool=read(pool_root/'token_pool.json')
alphabet=pool['alphabet'];tokens=pool['token_ids'];assert len(alphabet)==len(set(alphabet))==256
reverse={value:index for index,value in enumerate(alphabet)}

def block(trace_ordinal,hash_id):
    assert type(trace_ordinal) is int and 0<=trace_ordinal<65536
    assert type(hash_id) is int and 0<=hash_id<2**64
    key=trace_ordinal.to_bytes(2,'big')+hash_id.to_bytes(8,'big')
    digest=hashlib.sha256(b'kseo-agentx-qwen-block-v1\x00'+key).digest()
    offset=int.from_bytes(digest[16:24],'big')%len(tokens)
    result=[alphabet[x] for x in digest[:16]]+[alphabet[x] for x in key]
    result.extend(tokens[(offset+i)%len(tokens)] for i in range(38))
    assert len(result)==64 and bytes(reverse[x] for x in result[16:26])==key
    return result

def walk(rows,prefix=()):
    for i,row in enumerate(rows):
        path=prefix+(i,)
        if row['type']=='subagent':yield from walk(row['requests'],path)
        else:
            assert row['type'] in ('n','s')
            yield path,row

requests=materialized=blocks_checked=0
with out.open('xb') as destination:
 with gzip.GzipFile(filename='',fileobj=destination,mode='wb',mtime=0) as stream:
  for entry in manifest['traces']:
    path=source/entry['file'];assert sha(path)==entry['sha256']
    raw=gzip.decompress(path.read_bytes());assert hashlib.sha256(raw).hexdigest()==entry['original_line_sha256']
    trace=json.loads(raw);assert trace['hash_id_scope']=='local' and trace['block_size']==64 and trace['id']==entry['id']
    used=set();samples=[];count=0
    for address,row in walk(trace['requests']):
        hashes=row['hash_ids'];assert row['in']>0 and row['out']>=0 and len(hashes)*64==row['in']
        assert all(type(h) is int and 0<=h<2**64 for h in hashes)
        flags=[]
        if row['in']+row['out']>262144:flags.append('source_input_plus_original_output_exceeds_native_context')
        if row['out']==0:flags.append('zero_original_output_requires_explicit_no_generation_policy')
        record=dict(trace_ordinal=entry['ordinal'],trace_id=trace['id'],source_path=list(address),source_type=row['type'],source_input_tokens=row['in'],original_output_budget=row['out'],hash_ids_count=len(hashes),block_size=64,logical_recipe_length=len(hashes)*64,geometry_issues=[],budget_flags=flags)
        stream.write((json.dumps(record,separators=(',',':'))+'\n').encode())
        used.update(hashes);count+=1;requests+=1
        if len(samples)<2:samples.append(row)
    # Every distinct local hash key is exercised; each reconstructed block is
    # exactly64 verified-domain IDs and carries its reversible namespace/key.
    for h in sorted(used):block(entry['ordinal'],h);blocks_checked+=1
    for row in samples:
        ids=[token for h in row['hash_ids'] for token in block(entry['ordinal'],h)]
        assert len(ids)==row['in'];materialized+=1
    assert count==entry['requests']
assert requests==98827
expected=recipe['request_index_sha256'];assert sha(out)==expected
print(json.dumps(dict(passed=True,requests=requests,traces=len(manifest['traces']),distinct_blocks_exercised=blocks_checked,representative_payloads_materialized=materialized,index_sha256=sha(out),model_requests_sent=0,topology_complete=False,curve_execution_ready=False)))
PY
```

`source_geometry_profile.json`是完整源几何核对，`independent_audit.json`另从原始trace和官方词表文件读取并复核；独立CPU审计、示例执行和模型实测分别记账。源数据许可证与归属见源归档的LICENSE和SOURCE_NOTICE.md。
