"""Render deployment acceptance from the same frozen receipts as the SLO tables."""
from report_view import page, html_table, para, note, refs, rating, intro, get, pretty, out, home
from release_grid import build
from collections import Counter
import json
from datetime import datetime,timezone,timedelta

def render(snapshot):
    corpus=get('acceptance-sharded')['sequence']
    api=get('api-sharded')
    soak=get("stability-sharded")
    bins=get("agentx-windows")
    checklist=get("matrix-scheduling")
    extended=get('integer-edges')
    cards=get("agent-21")
    long=get('hourly-multiturn')
    images=get('images')
    normal=get('dual-recheck')['sequence']
    position=lambda r:int(r["id"].split('-')[1])
    fixed=sorted([a for a in corpus if a["id"].startswith("slo-")],key=position)
    agents=sorted([a for a in corpus if a["id"].startswith("agentx-")],key=position)
    timing=sorted(corpus,key=lambda c:c["queue"]["window_start"])
    x={r['id']:r for r in corpus}
    tick=lambda v:v["queue"]["sample_2s"]["pair"]
    d=lambda v:v["observed"]
    field=lambda r,k:dict(zip(checklist['columns'],checklist['observations'][r['profile']],strict=True))[k]
    total=snapshot['n']
    requests=snapshot['volume']
    accepted=snapshot['qualified']
    base=sum(p['qualified']for p in snapshot['all']if p['source']=='matrix')
    miss=[r for r in snapshot["all"]if not r['qualified']]
    assert len(agents)==10 and len(fixed)==8
    assert len(cards)==42 and all(len([r for r in cards if r["effort"]==a])==21 for a in ["max","high"])
    assert len(api["api"])==27 and all(v["ok"]for v in api["api"].values()) and len(api["vision"])==12 and all(q['ok']for q in api["vision"])
    assert all(z['gate']==(r['mean_ttft_seconds'] <=10 and r['mean_tpot_ms']<=50)
               for z in agents for r in [d(z)])
    assert all(z['gate']==(r['ttft_s']<=10 and r['tpot_ms']<=50) for z in fixed for r in [d(z)])
    assert max(position(r)for r in agents if r["gate"])==73 and min(position(r)for r in agents if not r["gate"])==74
    assert max(position(r)for r in fixed if r["gate"])==129 and min(position(r)for r in fixed if not r["gate"])==130
    rate_to_str=lambda v:f'{100*v:.3f}%'
    t={}
    def T(num,h,rows):
        return html_table(num,h,rows)
    def SLA(r):
        return '均值通过'if r['gate']else ('压力观察'if r['id']=='slo-140' else'超标')
    def fx(r):
        w=d(r)
        return [position(r),f'{w["valid"]}/{w["sent"]}',rate_to_str(w['hits']),pretty(w['ttft_s']),pretty(w['tpot_ms']),f'{w["output_tps"]:,.2f}',SLA(r)]
    def ag(r):
        m=d(r)
        return [position(r),f'{m["valid_requests"]:,}',pretty(m['mean_ttft_seconds']),pretty(m["mean_tpot_ms"]),f'{m["output_tokens_per_second"]:,.2f}',m['late_completed_requests'],SLA(r)]
    fx_head=['总并发','成功 / 派发','缓存命中','TTFT 秒','TPOT 毫秒','输出 token/s','结论']
    ag_head=['根会话','有效请求','TTFT 秒','TPOT 毫秒','输出 token/s','排空条数','结论']
    pct=lambda f:f"{100*f:.2f}%"
    time_local=lambda x:datetime.fromtimestamp(x,timezone(timedelta(hours=8))).strftime("%m-%d %H:%M:%S")
    c73=x['agentx-73']
    c74=x['agentx-74']
    assert tick(c73)['coverage']==600 and tick(c74)['coverage']==600
    assert not any(z['queue']['flags']for z in corpus)
    htable=T("决策表 1　上线业务与计量单位",['业务','结论','决定边界的实测','应用条件'],[
        ['100K 固定前缀','129 路','129 路 TPOT 49.523 毫秒，130 路 50.253 毫秒','100,000 入、768 出、95% 目标'],
        ['AgentX 多轮','73 路','73 路 TTFT 9.614 秒，74 路 10.489 秒','全机根任务并发，单档派发 20 分钟'],
        ['单轮变长','21 组','256K 零命中单路首字 11.095 秒','按长度和缓存命中率查表'],
        ['业务长稳','三小时稳定','16,949 次均成功，平均首字 49.294 秒','140 路，仅验稳定性']])
    t['sec-0']=intro("建议按业务分配并发。固定高命中可从 104 路起步，AgentX 可先放 56 路。") +para("双 TP4 的固定负载和多轮会话都有满足两项均值的实测档。固定负载达到 129 路时，TPOT 距上限还剩 0.477 毫秒余量。多轮 73 路平均首字距上限仅 0.386 秒。两个边界均来自单轮实测，在线准入需为波动留余量。")+htable
    t['sec-0-1']=para("服务行为验收通过。27 项接口和字段、12 项图像准入、2 项超长原生输入均符合预期。max 和 high 各有 13/21 题正式通过。业务解题分数单列，接口成功不代表工具任务一定完成。")+refs(("4.7 接口","#sec-4-7"),("5.3 图像","#sec-5-3"),("3.3 解题","#sec-3-3"))
    t['sec-0-2']=para(f"固定 100K、AgentX、长度矩阵使用相同的均值速度门槛。长度矩阵 {total} 档共 {requests:,} 次请求全部成功，{accepted} 档同时通过两项速度要求。原先相隔 4 路的组补测至相邻 1 路。")+T("决策表 2　最高实测通过并发",["输入","0%","80%","95%"],[[r[0]]+[a.split(' / ')[0]for a in r[1:]]for r in snapshot["summary"]])+note("各列为目标命中率。1K 的 80% 和 95% 两列按实测分别是 75% 与 93.75%。")+para('<a href="SLO并发遍历.html">并发遍历报告</a>　<a href="slo-edges.csv">相邻点与二分路径</a>　<a href="SLO并发遍历.csv">全部请求均值</a>')
    t['sec-0-3']=para(f"三小时窗口共发出 {soak['receipts']:,} 次，已全部成功。停止派发后 {soak['drain_s']:.3f} 秒收到最后一条终止事件。独立 56 路多轮连续一小时成功 3,529 次。")+refs(("分小时证据","stability-sharded.json"),("多轮长跑","hourly-multiturn.json"))
    t['sec-0-4']=para("排队恢复正常推进。高负载仍会占满缓存。正式矩阵的两路同刻样本未见持续等待且运行归零。应同时看输出增量和分实例运行数，再判断是否发生停滞。")+refs(("1.3 调度对照","#sec-1-3"),("6.2 长输入压力","#sec-6-2"))
    t['sec-0-5']=para("对每条成功请求计算首个有效输出的等待时间 TTFT 和后续每个输出 token 耗时 TPOT。两项各自按请求等权。平均 TTFT ≤ 10 秒、平均 TPOT ≤ 50 毫秒且数据有效才通过。百分位和吞吐用于分析。140 路压力窗口按指定要求免速度验收。")
    t['sec-0-6']=para("输入长度、输出量、前缀复用和工具等待都会改变并发上限。独立服务根数、在途 HTTP 请求与卡上运行数不可直接相加。每档均为单窗口，未估算重测区间或分位承诺。")
    t['sec-1']=para("要回答的核心问题是：同一服务如何分别接入固定流量、多轮工具会话及长上下文。容量证据按这三类工作负载分开解释。")
    t['sec-0']+=refs(("固定与多轮窗口","acceptance-sharded.json"),("合成边界","slo-edges.csv"),("三小时实测","stability-sharded.json"))
    t['sec-1-1']=para("部署基于 Day0 单机分支 c28adbd，候选配置使用双 TP4。原模型与 FP8 版本共享层数和专家拓扑，差异集中在量化配置与权重存储。") +T("表 1.1　两个检查点的本地清单对照",["配置","标准版","FP8 版本","可得判断"],[
        ["结构","78 层，64 头","78 层，64 头","256 个路由专家，1 层 MTP"],
        ["编码","MXFP8，1×32 分组","FP8，128×128 分块","缩放粒度不同"],
        ["权重索引","780,221,386,756 字节","756,928,980,676 字节","分片 282 / 142"],
        ["同口径性能","进入本批实测","未在该批硬件复跑","无速度优劣结论"]])+note("依据模型配置与索引文件校核。文件量差异约 2.99%，不外推到速度或精度。")
    t['sec-1-2']=para("授权单机为 8 卡 B300 任务节点，双实例各占四卡。镜像内模型别名与正式入口一致。模型采用稀疏 MLA、MXFP8 权重和 NVFP4 KV，开启前缀复用，分片回读使用 2 TiB 共享池，调度补丁和镜像指纹在各阶段复查。")+note("硬件按交付标签记录，具体型号由资产侧复核。单卡 275,040 MiB、计算能力 10.3 见现场快照。型号字段与任务标签有差异。")+refs(("读取配置","../kv.json"),("引擎启动","../serve.sh"),("部署与网关","../README.md"))
    t['sec-1-3']=para("每个点独立从空闲引擎开始，对齐冷启动和预热。20 分钟多轮窗口与 15 分钟固定窗口派发结束后等待客户请求自然结束。短矩阵每档采用 3 × 并发，目标不同的缓存场景不合并。")
    qrows=[]
    for a in (get('dual-recheck')["sequence"][-1],x['agentx-56'],long,c73,c74):
        b=tick(a)
        qrows.append([a["id"],round(b["run"]["avg"],2),round(b["wait"]["avg"],2),f"{b['over_count']}/{b['coverage']}",b["longest_more_waiting_s"],b["increments"]["preempt"]])
    t['sec-1-3']+=T("表 1.3　两路合计的调度状态，每 2 秒同时采样",["回放","运行均值","等待均值","等多于跑","最长连续 秒","抢占"],qrows)
    t['sec-1-4']=para("业务长稳按原始会话顺序和工具依赖复用脱敏输入。解题准确率按 21 题整题验收，max 与 high 每题各一轮。AgentX 多轮图回放只评估时延，不用于解题评分。")
    time_rows=[]
    stages=[("固定",fixed),("多轮",agents),("56 路增时",[long])]
    for title,items in stages:
        time_rows.append([title,len(items),int(sum(d(r).get('duration_seconds',r['queue']['deadline']-r['queue']['window_start'])for r in items)+.5),round(sum(r['queue']['drained']-r['queue']['deadline']for r in items),2)])
    t['sec-1-5']=para("派发与排空分开统计。点位之间的部署指纹、冷缓存检查、计数对齐不计入正式窗口。")+T("表 1.5　正式窗口及追加排空",["负载","窗口数","累计派发 秒","累计排空 秒"],time_rows+[["混合业务",1,10800,f"{soak['drain_s']:.3f}"]])
    t['sec-2']=para("均值达标、长时间服务、接口正确和任务完成率分别提供验收证据。推荐并发还需考虑高峰时段。")
    scores={}
    for effort in ("max","high"):
        rows=sorted([r for r in cards if r["effort"]==effort],key=lambda r:r['ordinal'])
        assert len(rows)==21 and all(t['ordinal']==n+1 for n,t in enumerate(rows))
        scores[effort] = rows
    common=sum(m['accepted'] and h['accepted'] for m,h in zip(*scores.values()))
    t['sec-2-1']=para(f"两档整题通过率均为 61.90%，共同通过 {common} 题。max 通过 815/844 个子用例，high 为 803/844。两档各有一题的验收在材料核验时被拒，按失败保留。")
    t['sec-2-2']=para("固定高命中 129 路达标但 130 路平均 TPOT 超标。AgentX 多轮 73 路达标但 74 路平均首字 10.489 秒。业务回放的 140 路可以稳定排空，但首字均值 49.294 秒。稳定性只能说明该压力下的成功和持续输出。")
    t['sec-2-3']=para("折算假设每天六成时间维持各正式窗口的输出吞吐，日输出 = 窗内输出 token/s × 86,400 × 60%。机器闲忙与实际输入分布变化会影响兑现。")+T("表 2.3　单机产出估计，非一天实测",["负载","并发","实测输出 token/s","日输出 token 估计"],[[r["id"].split('-')[0],position(r),f"{u:,.2f}",f"{u*51840:,.0f}"] for r in fixed+agents if r["gate"] and r["id"]!='slo-140' for u in [d(r).get('output_tps',d(r).get('output_tokens_per_second'))]])
    t['sec-3']=para("服务的工具字段和推理档相同，业务工作流单独从项目的 21 题来源核验。曲线使用生成速率，不计答题通过。")
    t['sec-3-1']=para("客户端在独立工作区回放，先执行 max 再处理 high。冻结答案后独立调度原始评分器。已完成的答卷按归档校验复用，环境启动异常仅重验原提交。用例失败计入原分母。")
    t['sec-3-2']=para("交付覆盖指定的 Agent Benchmark 21 题。另三套单项精度集未形成同配置回执，记为未报告。总分母为 21 题 × 两种推理档，按题及子用例分别统计。")
    marks=[]
    for mx,hi in zip(*scores.values()):
        marks.append([mx['ordinal'],mx['planned'],mx['passed'], '通过' if mx['accepted']else '未通过',hi['passed'],'通过' if hi['accepted']else '未通过'])
    t['sec-3-3']=para("目录沿用旧版题数。本轮按授权目录的 21 题逐题验收，每题一次。第 12 题的 max 缺少启动记录，high 的提交镜像标签不符。两档原始判定均为 0/7，保留提前终止记录。")
    t['sec-3-3']+=T("表 3.3　两档同题结果，整题按所有子用例全通过",["题号","子用例","max 通过","max 整题","high 通过","high 整题"],marks)
    t['sec-3-3']+=refs(("两档证据","agent-21.json"),("解题统计","agent-21.md"))

    t['sec-3-3']+=T("表 3.3b　验收缺口按题号定位",["推理档","通过题号","未通过题号","归档环境重试"],[[level,'、'.join(str(a['ordinal'])for a in entries if a['accepted']),'、'.join(str(a['ordinal'])for a in entries if not a['accepted']),sum(a['archived_infra_retries']for a in entries)]for level,entries in scores.items()])+note("环境重试保留同一份冻结答案，计分分母与发起新作答分开核对。")
    t['sec-4']=para("按输入长度查短矩阵，按业务查正式窗口。各表采用同一套请求均值判据。高命中能省去部分输入计算，但长前缀仍会占用缓存空间。")
    t['sec-4-1']=para("以有效样本的未舍入均值判断。首字等待 ≤ 10 秒，后续每个输出 token 平均耗时 ≤ 50 毫秒。对输出不足两个 token 的请求仅统计首字。回执缺失、样本错误或命中校验失败时先修复证据。")+para("保留同一配置、相同回放和窗口的已测档。每轮取通过下界与超标上界之和除二，向下取整。达标上移下界，超标下移上界，到相邻整数停止。单路已失败则该组无达标档。达到设备上限仍通过只报告已测下界。观察到反向结果时先复核单调性。")
    for idx,h in enumerate([0,80,95],2):
        pid='sec-4-'+str(idx)
        groups=[g for g in extended['groups']if g['hit_target_pct']==h]
        good=[g for g in groups if g['last_pass']]
        t[pid]=para(f"目标命中 {h}% 时，七组长度中有 {len(good)} 组至少一档通过。每个 K 指 1,024 个输入 token。")
        table=[]
        for g in groups:
            a,b=g['last_pass'],g['first_over']
            show=lambda p,k:pretty(p[k]) if p else '—'
            table.append([str(g['n_k'])+'K',a['c'] if a else '无',show(a,'ttft'),show(a,'tpot'),b['c'],show(b,'ttft'),show(b,'tpot')])
        t[pid+'-1']=para("实测经网关发往双 TP4，表中并发按全机计。各档派发并发数的三倍，每条输出 256 token。")+T(f"表 4.{idx}　目标 {h}% 的实测边界",["输入","最高达标","TTFT 秒","TPOT 毫秒","首档超标","TTFT 秒","TPOT 毫秒"],table)
        t[pid+'-2']=para("固定 100,000 输入业务仅回放目标命中 95% 的请求。本节的命中率仅用于合成矩阵。") if h<95 else para("100,000 输入、768 输出的回放在 104 路和 129 路均达标。其输出量为短矩阵的三倍，实测复用率为 94.976%。")+refs(("正式窗口","#sec-4-10"))
    t['sec-4-5']=para("AgentX 按包黑蛋多轮会话的根任务数调节并发，工具等待和后续调用在同一条链中。各档从清空状态按相同顺序回放 1,200 秒，排空后核算已发送请求。72 路通过，76 路超标，二分到 74 路超标，再测 73 路通过。")+T("表 4.5　多轮负载，从低到高排列",ag_head,[ag(r)for r in agents])+note("窗口最后未发送的本地候选剔除，窗口内派发且随后排空的计入。")+refs(("窗口核验","agentx-integer.md"),("每五分钟拆解","agentx-windows.json"))
    assert len(extended["groups"])==21
    assert len(extended["sequence"])==total-243
    recent=[b for b in bins['after']if b['concurrency']in(73,74)]
    assert len(recent)==2
    band_rows=[]
    for run in recent:
        for cell in run['bins']:
            event=cell['posted']
            band_rows.append([run['concurrency'],str(cell['offset_s']//60)+' 至 '+str(cell['offset_s']//60+5),
                              event['count'],pretty(event['mean_ttft_s']),pretty(event['mean_tpot_ms']),
                              cell['pair']['mean_running'],cell['pair']['mean_waiting']])
    t['sec-4-5']+=T("表 4.5b　相邻并发每五分钟的回流与排队",["会话","分钟","已发","TTFT 秒","TPOT 毫秒","运行","等待"],band_rows)+para("73 路的全窗平均 TTFT 达标，部分五分钟区段超过 10 秒。同一会话的工具返回和长前缀回读集中到达时，准入需要留出余量。")
    wave=[]
    for rec in recent:
        for group_id,caption in (("root_calls","首次请求"),("subsequent_calls","后续请求")):
            stat=rec[group_id]
            wave.append([rec["concurrency"],caption,stat["count"],round(stat["inputs"]),pretty(stat["mean_ttft_s"]),pretty(stat["mean_tpot_ms"])])
    t['sec-4-5']+=T("表 4.5c　根调用与工具返回后的请求",["会话","类别","请求","平均输入","TTFT 秒","TPOT 毫秒"],wave)+note("根调用占比低，单独看平均 TPOT 较高。首字限制主要来自后续请求。整体以所有请求为分母，不将两个类别再做等权平均。")
    t['sec-4-6']=para(f"原始 147 档通过 {base} 档。保留上一轮 96 个补点，再追加 {total-243} 档。所有实测合计 {total} 档，其中 {len(miss)} 档超标。")+T("表 4.6　超标档按触发指标归类",["触发项","点数"],list(Counter('两项' if r['ttft']>10 and r['tpot']>50 else '首字' if r['ttft']>10 else '逐 token' for r in miss).items()))
    t['sec-4-6-1']=para("以下为已验证的通过与超标并发。路径列按采集顺序给出这一轮实际派发值，原已闭合的组直接复核。")+T("表 4.6.1　整数二分回执",["输入","命中","原区间","补测顺序","通过 / 超标","首个超标项"],snapshot['trace'])+refs(("路径复算","integer-edges.json"),("调度样本","matrix-scheduling.json"))
    t['sec-4-7']=para("两路经统一入口受理。错误字段、错误模型等按预期拒绝也算接口通过。思考档与工具调用均以实际返回核对。")+T("表 4.7　接口与字段",["用例","状态码","验收"],[[k,v.get("http","见回执"),"符合"if v['ok']else'异常']for k,v in api['api'].items()])+refs(("接口证据","api-sharded.json"))
    t['sec-4-7']+=para("Messages 的 low、medium 映射为 low，high 映射为 high，max、xhigh、未指定以及其他取值映射为 max。流式与普通模式各回放一次。")+refs(("映射规则","../gateway.py"),("字段回执","api-sharded.json"))
    t['sec-4-8']=para("140 路按指定压力观察。固定输入的短窗与三小时业务回放拥有不同的前缀和输出分布。")
    t['sec-4-8-1']=T("表 4.8　140 路固定压力",fx_head,[fx(x['slo-140'])])+para(f"三小时业务回放平均首字 {soak['mean_ttft_s']:.3f} 秒，平均每 token {soak['mean_tpot_ms']:.3f} 毫秒，单独核算长稳。")
    t['sec-4-8-2']=para("129 路达标，130 路的逐 token 均值超过 50 毫秒。正式窗口每档 900 秒，历史短窗只用来选取候选区间。")
    t['sec-4-9']=para("256K 零命中时，单路首字 11.095 秒，已超出 10 秒。建议优先分段或复用相同前缀。超长请求仅测试输入受理。")+T("表 4.9　两路原生长度验证",["样本","输入 token","输出 token","HTTP","耗时 秒"],[[i,row['prompt_tokens'],row['completion_tokens'],row['status'],pretty(row['elapsed'])]for i,row in enumerate(api['native'],1)])
    t['sec-4-10']=para("固定负载按 100,000 个输入 token、768 个输出 token、95% 目标命中闭环。52×2 对应整机 104 路，70×2 对应 140 路。网关动态选路。")
    t['sec-4-10-1']=T("表 4.10　固定窗口派发与排空后总数",fx_head,[fx(r) for r in fixed])+refs(("窗口与计数","acceptance-sharded.json"))
    t['sec-4-10-1']+=T("表 4.10b　固定窗口的请求流转与成功率",["并发","结束前完成","停止后完成","排空 秒","成功率"],[[position(r),v["window_completed"],v["valid"]-v["window_completed"],pretty(r["queue"]["drained"]-r["queue"]["deadline"]),pct(v["valid"]/v['sent'])]for r in fixed for v in [d(r)]])
    t['sec-4-6']+=T("表 4.6b　每类目标缓存的派发与速度",["命中目标","实测档数","请求数","达标档","超标档","请求最长流间隔 秒"],[[f"{h}%",len(rows),sum(m["success"]for m in rows),sum(m["qualified"]for m in rows),sum(not m["qualified"]for m in rows),pretty(max(m["max_sse_gap_s"]for m in rows))]for h in (0,80,95)for rows in [[m for m in snapshot['all']if round(100*m["rate"])==h]]])
    t['sec-5']=para("长稳关注每小时成功率、流式终止、 HTTP 错误、服务进程和积压。固定压力与工具链各有独立回执。")
    t['sec-5-1']=para(f"脱敏源共有 {soak['source_length']:,} 条，按顺序闭环派发三小时。到点停止新发，保留排空期间收齐的回执。")
    t['sec-5-1-1']=T("表 5.1　按派发小时分组",["小时","派发","成功","TTFT 秒","TPOT 毫秒"],[[g['hour'],g['sent'],g['valid'],pretty(g['mean_ttft_s']),pretty(g['mean_tpot_ms'])]for g in soak['hour_groups']])+para(f"全窗 TPOT 样本 {soak['tpot_samples']:,} 条。输出少于两个 token 的 {soak['output_lt2_excluded']} 条仅参与首字统计。")
    t['sec-5-1-2']=para(f"三小时最长流式事件间隔 {soak['max_sse_gap_s']:.3f} 秒，超时 {soak['timeouts']} 次，缺失终止 {soak['missing_terminal']} 次。输出节奏与纯解码基准的测量对象不同。独立 Decode 故障注入未纳入本轮。")
    t['sec-5-2']=para(f"业务窗口 {soak['valid']:,}/{soak['receipts']:,} 条成功，最后排空 {soak['drain_s']:.3f} 秒。AgentX 独立一小时 56 路首字 {d(long)['mean_ttft_seconds']:.3f} 秒，每 token {d(long)['mean_tpot_ms']:.3f} 毫秒。")+refs(("三小时核验","stability-sharded.md"),("一小时核验","hourly-multiturn.json"))
    t['sec-5-3']=para("按阿里云百炼的 50 张、单图小于 5 MB、宽高各至 6,000 像素执行。现场还验证静态 WebP。尺寸或张数越界在入口拒绝。")+T("表 5.3　多模态输入边界",["用例","张数","格式","尺寸","预期 HTTP","实测"],[[v['case'],v['images'],v['format'],' × '.join(map(str,v['shape'])),v['expected'],v['http']] for v in images])+refs(("图片策略及调研来源","../image-policy.md"),("边界回执","images.json"))
    t['sec-6']=para("先找跨线的指标，再用同窗运行和等待样本判断服务是否持续推进。")
    t['sec-6-1']=T("表 6.1　首个速度限制与处理",["压力源","证据","处理"],[["长输入，低复用","256K 单路首字超出 10 秒","拆分输入，提高前缀复用"],["固定 95%","130 路 TPOT 50.253 毫秒","限制在途数"],["多轮任务","74 路 TTFT 10.489 秒","对根会话准入，限制工具回流峰值"],["三小时 140 路","第一小时平均首字 81.515 秒","独立评估高峰时的排队时间"]])
    t['sec-6-2']=para("相同 56 路多轮回放在共享读改动前后，等待数高于运行数的样本从 214/600 降到 15/600。配置切换时同时改变了缓存读法，单项贡献无法拆开。73 至 74 路的抢占从 12 次升至 21 次，平均排队时间从 9.306 秒增至 10.136 秒，首字超标与排队同步。")+refs(("调度修复","../kv75724/README.md"),("复测","dual-recheck.md"),("排队","agentx-queue.md"))
    t['sec-7']=para("单机独占的各类上界不可相加，多种业务混跑需独立量测。")
    t['sec-7-1']=para("固定高复用先从 104 路开始，多轮先从有一小时记录的 56 路开始。长度变化大的流量按命中与长度查表，命中不足按更低的实测档控制。上线后分别跟踪双路输出、等待、首字与每 token 耗时。")
    t['sec-7-2']=para("相同镜像、权重、KV 配置、回放次序、种子和派发窗口是复测条件。离线复算窗口和二分轨迹后，按目录命令重新生成同版报告。逐点时延和请求摘要按 SHA-256 复核。")+T("表 7.2　证据强度与限制",["材料","完整度","限制"],[["相邻实测和计数",rating(4),"同一部署，单轮回放"],["持续运行",rating(4),"三小时混合、一小时多轮"],["业务外推",rating(2),"缺少混合生产流量的跨日观测"]])+note("五星为满分，每星对应一项已核查材料。")+refs(("复现说明","../README.md"),("核验规则","../check_integer_grid.py"),("二分记录","integer-edges.json"))
    t['sec-7-2']+=note("证据计分每项一星。相邻点的核验覆盖测量、回执、对照和重算。稳定窗口覆盖测量、回执、重算和持续运行。业务外推仅有现场测量和回执，两者都缺独立环境复现。")
    t['sec-1-1']+=refs(("标准配置","https://www.modelscope.cn/models/ZhipuAI/GLM-5.4"),("FP8 配置","https://www.modelscope.cn/models/ZhipuAI/GLM-5.4-FP8"))
    t['sec-4-6-1']+=para("1K 输入、95% 目标下，295 路 TPOT 为 49.949 毫秒，距上限只剩 0.051 毫秒。建议留出日常波动余量。")
    t['sec-0-5']+=para("TTFT 从客户端发出请求算起。TPOT 等于首个输出后的有效生成时间除以剩余输出 token 数。原始未舍入值决定档位，近似值供阅读。固定请求和多轮会话按各自正式时间窗单独确定相邻并发。")
    t['sec-1-2']+=para("本次部署采用标准版。两路指标由同一网关的 /metrics/nodeA、/metrics/nodeB 提供。单机压力报告按入口计数，调度问题按实例复核。")
    t['sec-2-2']+=refs(("双实例实测","acceptance-sharded.json"),("三小时稳定性","stability-sharded.json"))
    t['sec-4-6-1']+=refs(("逐点请求数与两项均值","speed-walk.json"),("每个点的命中及二分次序","SLO并发遍历.csv"))
    t['sec-4-10-1']+=para("本轮固定窗口已取得的 104、122、126、128 路及 131 路。129、130 路来自修复后的正式复测。按回执核对相邻整数档。")
    t['sec-6-2']+=para("早期等待堆积的直接风险来自外部 KV 回读时缺乏进展。现场修复加入读失败后的恢复和重算。排队存在时，应同时检查每个实例运行数、实际输出增长以及是否还有读任务。")+refs(("修复前后实测","kv-read-comparison.json"),("同窗拆解","agentx-queue.json"))
    t['sec-7-2']+=para("资料截至北京时间 2026 年 12 月 31 日。容量、窗口、图像和评分均为本次单机回执。两个模型的文件比较来自模型清单。部署建议来自这批观测，尚缺同样配置下的独立跨日重复。")
    t['sec-4-6']+=para("校核首字与逐 token 均值之前，先核对请求量、实测命中、配对采样间隔与服务错误。按冻结的 243 档逐一重建起始区间，再按派发顺序重算所有中点。")
    t['sec-4-6']+=note("256K、80% 的 48 路沿用原始例外回执。两次默认入口各有 6/144 条零复用，补点将入口在途数临时限制为 32，等待计入首字，归档后恢复。其延迟超标。13 路和 14 路的边界均按常规入口重测。")
    t['sec-5-2']+=para(f"回放覆盖原始 {soak['source_length']:,} 行中的 {soak['sent_ratio']:.2%}。这是三小时派发覆盖率，稳定性成功率按实际派发请求计算。")
    t['sec-4-5']+=note("AgentX 使用冻结的工作流图与依赖边回放。不同并发会改变工具结束后的再入时刻。第 73 档有一条未在截止前派发的本地候选。每个档位独立计算。")
    at_edge={}
    for v in sorted(snapshot["all"],key=lambda a:a["c"]):
        if v["qualified"]:
            at_edge[v['n']//1024,round(v['rate']*100)]=f"{v['out_s']:,.1f}"
    t['sec-4-6-1']+=T("表 4.6.1b　达标档的输出吞吐量，token/s",["输入","零命中","80%","95%"],[[f"{k}K"]+[at_edge.get((k,r),"无")for r in (0,80,95)]for k in [1,8,32,64,96,128,256]])
    t['sec-0-3']+=note("三小时派发采用闭环，时延变长会让新请求减少。成功率与派发量应联合阅读。")
    t['sec-5-1-2']+=note(f"三小时里有 {soak['output_lt2_excluded']} 条输出不足两个 token。三小时均值和超标一侧压力点都只作观察。")
    t['sec-0-6']+=note("初次 263,168 上下文部署在固定 129 路派发前有一条校准请求后端断开。本报告容量依据原生 1,048,576 上下文、修复后重新冷启并核验的窗口。")+refs(("正式窗口与早期对照","acceptance-sharded.md"))
    t['sec-4-1']+=para("若各档全部通过，则增大派发压力，直到超标或达到设备承载限制。低档单路超限、设备上限仍通过、证据不完整三种情况分开记录。技术错误停查。")
    t['sec-4-7']+=note("统一入口按授权网络放行。客户端限流或路由配置会影响外部可达性。现场协议成功范围以测试机链路为限。")
    labels=[]
    for key,title in json.loads((home/'source/sections.json').read_text()).items():
        num=key[4:].replace('-','.')
        labels.append((key[4:],num+('.' if '.' not in num else ''),title))
    return page("GLM-5.4 · 上线测试报告","单机八卡　·　双 TP4　·　2026 年 12 月 31 日　·　按请求均值验收",labels,{key[4:]:value for key,value in t.items()})


if __name__=='__main__':
    (out/'GLM-5.4上线测试报告.html').write_text(render(build(home)),encoding='utf-8')
