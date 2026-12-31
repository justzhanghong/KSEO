import json
import csv
from pathlib import Path
from speed_grid import bracket,next_point


def load(path):
    return json.loads(path.read_text())


def stats(values):
    return "、".join(str(z)for z in values)


def tag(probe):
    failed=[]
    if probe['ttft']>10:
        failed.append("TTFT")
    if probe['tpot']>50:
        failed.append("TPOT")
    return "+".join(failed) if failed else "通过"


def order(group):
    k=round(group['rate']*100)
    return k,group['n']//1024


def build(root):
    out=root/'results'
    curves=load(out/'speed-walk.json')
    history=load(out/'integer-edges.json')
    evidence=load(out/'matrix-scheduling.json')
    groups=history['groups']
    whole=sorted(curves,key=lambda r:(order(r),r["c"]))
    n=len(whole)
    volume=sum(v["count"]for v in whole)
    graded=sum(v["qualified"]for v in whole)
    extra=n-243
    assert len(groups)==21
    assert all(r["hit_check"] and r["success"] == r["count"] for r in whole)
    assert all(v["qualified"]==(tag(v)=="通过")for v in curves)
    assert all(b['first_over']['c']==(b['last_pass'] or {}).get('c',0)+1 for b in groups)
    table={}
    details=[]
    condensed=[]
    for group in groups:
        k,h=group['n_k'],group["hit_target_pct"]
        passed=group["last_pass"]
        failed=group["first_over"]
        upper=failed['c']
        good=passed["c"]if passed else None
        all_cases={r["c"]:r for r in whole if order(r)==(h,k)}
        valid={r["c"]:r["qualified"]for r in all_cases.values()}
        assert bracket(valid)==(good or 0,upper) and next_point(valid)is None
        left=passed or failed
        row=[f"{k}K",f"{h}%",len(all_cases),f"{left['hit']:.3%}",good,f"{passed['ttft']:.3f}"if good else None,
            f"{passed['tpot']:.3f}" if good else None, upper,f"{failed['ttft']:.3f}",f"{failed['tpot']:.3f}",tag(failed)]
        trace=' → '.join(str(t['level'])+(' 通过' if t['passed']else' 超标')for t in group['steps']) or "原始边界已闭合"
        row+= [trace]
        table[k,h]=("单路超标" if not good else f"{good} / {upper}")
        condensed.append(row)
        before=group['before']
        details.append([f"{k}K",f"{h}%",f"{before[0] or '无'}/{before[1]}",trace,table[k,h],tag(failed)])
    arrays=[]
    for size in [1,8,32,64,96,128,256]:
        arrays.append([str(size)+'K']+[table[size,h] for h in (0,80,95)])
    assert n==147+96+len(history["sequence"])
    assert sum(d["count"] for d in whole if d["source"]=="matrix")==6993
    title_line=["长度","目标命中","点数","边界命中率","达标最大并发","通过 TTFT 秒","通过 TPOT 毫秒","超限最小并发","超限 TTFT 秒","超限 TPOT 毫秒","超限原因","二分实测次序"]
    with (out/'slo-edges.csv').open('w',encoding='utf-8-sig',newline='')as fh:
        w=csv.writer(fh,lineterminator='\n')
        w.writerow(title_line)
        w.writerows(condensed)
    return dict(all=whole,volume=volume,n=n,qualified=graded,extra=extra,summary=arrays,edges=condensed,trace=details,columns=title_line)

def make_page(stock):
    from report_view import page,html_table,para,intro,pretty,note
    cap=stock['n']
    data=stock['all']
    title="GLM-5.4 · 整数并发 SLO 实测"
    contents=[("sum","1.","哪些并发达标"),("edge","2.","通过档与超标档"),("steps","3.","二分取点与计算")]
    summary=intro(f"{len(stock['edges'])} 个组合均收窄到相邻整数。{cap} 个实测点，{stock['volume']:,} 个请求全部成功。")
    summary+=para("表内数字为最高实测达标并发。速度要求首字均值 ≤ 10 秒且平均逐 token 耗时 ≤ 50 毫秒。单路超标表示并发 1 已测得超标，无可通过的正整数点。")
    summary+=html_table("表 1　各输入与目标命中下的实测上界",["输入","0%","80%","95%"],
                  [[r[0]]+[v.split(" / ")[0]for v in r[1:]] for r in stock["summary"]])
    summary+=note("输入按 1K = 1,024 token，输出固定 256 token。各实例共享入口，总并发按请求计。表中命中是目标值。1K 的 80%、95% 两列因缓存块对齐实际分别为 75.00%、93.75%。")
    summary+=para("零命中 256K 的单路 TTFT 已达 11.095 秒。建议将未命中的超长输入分流。达标最高档为一次短窗观察，未覆盖同一并发的生产波动。")
    primary=para("通过和超标档均为真实观测，两个相邻点的均值用原精度比较，表内显示三位小数。每条请求的首字和逐 token 耗时分别等权平均。")
    for t in (0,80,95):
        pts=[r for r in stock["edges"] if r[1]==str(t)+"%"]
        primary+=html_table(f"表 {2+[0,80,95].index(t)}　目标命中 {t}%，按请求均值验收",
                       ["输入","实际命中","最高通过","TTFT 秒","TPOT 毫秒","相邻超标","TTFT 秒","TPOT 毫秒","超标项"],
                       [[r[j]if r[j]is not None else '无' for j in (0,3,4,5,6,7,8,9,10)]for r in pts])
    how=para("首轮 7 个并发档 1、2、4、8、16、32、48 覆盖 21 组。向上扩展至实测超标，将旧有观测作为初始端点。每轮选择向下取整的中点，通过就上移通过侧，否则下移超标侧。单路超标的情形单独列出。缓存超出容差、未完成响应或非单调曲线需要复核，不能当作时延边界。")
    how+=html_table("表 5　原有边界与整数二分轨迹",["输入","目标","原区间","按发生顺序列出实测","相邻结论","限制项"],stock['trace'])
    how+=para("每点有三个请求轮次，输入、输出、实测缓存和逐请求速度均由原始回执复核。短窗共 3 × 并发量，无持续派发补压。缓存目标的容差取 0.5 个百分点与 256 个 token 占输入长度的比例二者较大值。速度考察采用 TTFT 与 TPOT 的原始均值。")
    how+=note("矩阵按结果分组，固定高命中窗口和 AgentX 的并发意义各自独立。相邻一档的差异可能小于运行波动，线上配额需要另留余量。")
    how+=note("旧矩阵有一处例外。256K、80%、48 路曾限在途 32，包含入口排队。默认配置下继续测得 13 路通过、14 路超限。")+para('<a href="replay-journey.md">历史例外</a>　<a href="integer-edges.json">每次二分及摘要</a>')
    sheets={'sum':summary,'edge':primary,'steps':how}
    for no,pct in enumerate((0,80,95),4):
        aid='cache'+str(pct)
        contents.append((aid,str(no)+'.',f'目标命中 {pct}%'))
        sheets[aid]=para("每种长度都从独立的缓存初始状态测试。各组先派发基础并发，后续点使用同长度、同目标的 48 路原种子。")
        for pos,k in enumerate([1,8,32,64,96,128,256],1):
            section=aid+"-"+str(pos)
            contents.append((section,f'{no}.{pos}',f'{k}K 输入'))
            v=[p for p in data if order(p)==(pct,k)]
            best=next((p for p in v[::-1] if p["qualified"]),None)
            first=next(p for p in v if not p["qualified"])
            text=f"达标上界 {best['c']} 路，超标下界 {first['c']} 路。"if best else "最低可派发档 1 路已超标。"
            tab=[[m["c"],f'{m["hit"]:.3%}',m["success"],pretty(m["ttft"]),pretty(m["tpot"]),f"{m['out_s']:.1f}",tag_id]for m,tag_id in [(u,tag(u))for u in v]]
            sheets[section]=para(text)+html_table(f"明细　{k}K / {pct}%",["并发","实测命中","成功次数","平均 TTFT 秒","平均 TPOT 毫秒","输出 token/s","结论或超标项"],tab)
    contents.append(("src","7.","依据和适用边界"))
    sheets["src"]=para("GLM-5.4 双 TP4 现场复算。原始点按输入长度、缓存目标、并发去重，时延按实际请求算术平均，判定与证据签名详见原精度 CSV。每个实测档仅一轮。现场独立复算尚缺跨日期的重复观测。")+para('<a href="SLO并发遍历.csv">逐档实测 CSV</a>　<a href="slo-edges.csv">21 组相邻结果与实测路径</a>')+note("复核范围与各轮采集时间见 12 月 31 日部署验收报告。")
    return page(title, "GLM-5.4 双 TP4　·　1K 至 256K　·　按两项请求均值验收",contents,sheets)
