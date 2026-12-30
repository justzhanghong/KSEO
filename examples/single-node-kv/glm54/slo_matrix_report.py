"""Publish a standalone HTML and CSV from tested points. No live model access."""
import csv
import json
import math
from html import escape
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"
RATES = [0, 80, 95]
LENGTHS = [1, 8, 32, 64, 96, 128, 256]
INITIAL = [1, 2, 4, 8, 16, 32, 48]


def verdict(row):
    issues = []
    if not row["hit_check"]:
        issues.append("命中偏离")
    if row["ttft"] > 10:
        issues.append("首字")
    if row["tpot"] > 50:
        issues.append("逐字")
    return "、".join(issues) if issues else "通过"


def series(records):
    index = {}
    for r in records:
        key = (r["n"] // 1024, round(r["rate"]*100))
        c = r["c"]
        if key not in index:
            index[key] = {}
        assert c not in index[key] and r["n"] == key[0]*1024 and r["m"] == 256
        assert r["count"] == r["success"] == 3*c
        assert all(math.isfinite(r[s]) and r[s] >= 0 for s in ("ttft", "tpot", "hit"))
        assert r["latency_slo_pass"] == (r["ttft"] <= 10 and r["tpot"] <= 50)
        assert r["qualified"] == (verdict(r) == "通过")
        index[key][c] = r
    assert set(index) == {(k,h) for k in LENGTHS for h in RATES}
    for points in index.values():
        assert sorted(c for c,r in points.items() if r["source"] == "matrix") == INITIAL
    return index


def edges(points):
    good = [c for c,r in points.items() if r["qualified"]]
    bad = [c for c,r in points.items() if not r["qualified"]]
    last = max(good, default=None)
    first = min(bad, default=None)
    upper = min((c for c in bad if last is None or c>last), default=None)
    if last is None:
        note = "单路超标"
    elif first is None:
        note = "达到引擎槽上限" if last==384 else "上界待测"
    elif first < last:
        note = "曲线交错"
    else:
        note = "相邻实测档"
    return last, first, upper, note


def generate(records, title):
    data=series(records)
    count=len(records)
    ok=sum(r['qualified'] for r in records)
    hits=sum(r['hit_check'] for r in records)
    total=sum(r['success'] for r in records)
    def anchor(k,h):
        return f"len-{k}-rate-{h}"
    def cell(text, kind=""):
        return f'<td class="{kind}">{escape(str(text))}</td>'
    def link(c):
        return "—" if c is None else str(c)
    def grid(labels, rows):
        head="".join(f"<th>{escape(h)}</th>" for h in labels)
        return f'<div class="wide"><table><thead><tr>{head}</tr></thead><tbody>'+''.join(f'<tr>{r}</tr>'for r in rows)+'</tbody></table></div>'
    summary=[]
    for k in LENGTHS:
        row=cell(str(k)+"K")
        for h in RATES:
            last, first, upper, note=edges(data[k,h])
            label="未通过" if last is None else f"{last} / {link(upper)}"
            if note=="曲线交错":
                label+=" *"
            row+=f'<td><a href="#{anchor(k,h)}">{label}</a></td>'
        summary.append(row)
    n_pass=sum(r["latency_slo_pass"] for r in records)
    html=[f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)}</title>
<style>
*{{box-sizing:border-box}}body{{background:#f4f7fa;margin:0;color:#132e3e;font:15px/1.65 system-ui,"Microsoft YaHei",sans-serif}}
main{{max-width:1120px;margin:auto;padding:36px 20px 70px}}article,section{{background:white;border:1px solid #dbe3e8;border-radius:12px;padding:22px;margin:18px 0}}
h1,h2,h3{{line-height:1.35;margin:0 0 12px}}h1{{font-size:clamp(23px,3vw,34px)}}h2{{font-size:21px}}h3{{font-size:17px}}
a{{color:#07678a;text-underline-offset:3px}}.wide{{overflow:auto}}table{{width:100%;border-collapse:collapse;text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}}
td,th{{padding:7px 10px;border-bottom:1px solid #e1e9ed}}th{{background:#eaf0f5;color:#325469;font-size:13px}}td:first-child,th:first-child{{text-align:left}}
.good{{background:#dcf5ea;color:#07553d}}.fail{{background:#ffebdf;color:#9b3218}}tr:hover{{background:#f5f9fc}}
p{{max-width:79em}}.accent{{color:#00694d}}.tabs a{{display:inline-block;padding:3px 12px 3px 0}}section{{scroll-margin-top:16px}}
@media print{{body{{background:white;font-size:10px}}main{{padding:0}}.wide{{overflow:visible}}td,th{{padding:3px}}section{{break-inside:avoid}}.tabs{{display:none}}}}
</style>
<main id="start"><h1>{escape(title)}</h1>
<p>双 TP4 · 固定输出 256 token · 冷缓存起步 · 1K = 1,024 token</p>
<article><h2>最高通过 / 紧邻更高超标档</h2>
<p>每格可跳转至原始测点均值。速度双达标 {n_pass}/{count}，实际命中率核验通过 {hits}/{count}，两者同时达标 {ok}/{count}。共完成 {total:,} 次请求。</p>""",
          grid(["输入"]+[f"目标命中 {h}%" for h in RATES],summary),
          """<p>一条请求权重为一。平均 TTFT ≤ 10 秒且平均 TPOT ≤ 50 毫秒同时满足才通过速度门槛。表格显示三位小数，判定使用原始浮点数。TTFT 计至首个有效输出，TPOT 为首个输出至最后一次输出的耗时除以其余输出 token 数。</p>
<p>每点独立清空并预热目标前缀，每路连续三次，共 3 × 并发量。表内实测命中率按输入 token 总量加权。允许偏差为 0.5 个百分点和 256 个 token 占输入长度比例中的较大值。短输入需结合实测列。命中偏离单列，容量统计只采用命中校验通过的档位。</p>
<p>基础遍历为 1、2、4、8、16、32、48 路。若最高档仍通过，附加探测依次从 64 路向上，最高为双路引擎 384 个序列槽位（单引擎 192）。通过档与超标档之间按实测缩小间隔，低档可至 1 路，其余至 4 路。单路超标代表该目标下 1 路均值也未通过。组内真实命中请查看下方实测列。1K 的 80% 目标在块对齐后常见实测 75%，95% 目标常见实测 93.75%。星号表示低档曾超标而更高档通过。未测整数不推定成绩。</p>
<p>1K 档的目标 80% 和 95% 对应实测 75% 和 93.75%，短前缀受缓存块粒度影响。每档复用原始输入配置，动态附加点采用相同测量轮次。附加点复用同组 48 路种子。回放、固定 100K 输出 768 的 900 秒窗口和多轮工具调用分别计量。高并发数据只适用于本输入长度、目标命中和采样方式。</p></article>"""]
    detail=[]
    cols=["来源","输入 token","目标命中 %","实测命中 %","并发","成功","Mean-TTFT (s)","Mean-TPOT (ms)","速度判定","命中核验","输出 token/s","请求摘要 SHA256"]
    for h in RATES:
        html.append(f'<h2>目标命中 {h}%</h2><div class="tabs">'+''.join(f'<a href="#{anchor(k,h)}">{k}K</a>'for k in LENGTHS)+'</div>')
        for k in LENGTHS:
            points=data[k,h]
            last,first,upper,note=edges(points)
            html.append(f'<section id="{anchor(k,h)}"><h3>{k}K · 目标命中 {h}%</h3>')
            html.append(f'<p>最高通过 {link(last)} 路，首个超标 {link(first)} 路。{note}。</p>')
            table=[]
            for c,r in sorted(points.items()):
                src="原矩阵" if r["source"]=="matrix" else "补测"
                hits=r['hit']*100
                status="通过" if r["latency_slo_pass"] else "超标"
                hit_label="符合" if r['hit_check'] else "偏离"
                detail.append([src,r["n"],h,hits,c,r['success'],r['ttft'],r['tpot'],status,hit_label,r['out_s'],r['requests_sha256']])
                table.append(cell(c)+cell(src)+cell(f"{hits:.3f}%")+cell(r["success"])+
                             cell(f"{r['ttft']:.3f}","fail" if r["ttft"]>10 else "")+
                             cell(f"{r['tpot']:.3f}","fail" if r["tpot"]>50 else "")+
                             cell(f"{r['out_s']:.1f}")+cell(verdict(r),"good" if r["qualified"] else "fail"))
            html.append(grid(["并发","来源","命中率","成功","首字 秒","TPOT 毫秒","输出 token/s","判定或超标项"], table))
            html.append('<p><a href="#start">返回并发总表</a></p></section>')
    html.append('</main></html>')
    return "".join(html),cols,detail

def main():
    import argparse

    parser=argparse.ArgumentParser()
    parser.add_argument("evidence",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("--title",default="GLM-5.4 并发遍历实测")
    args=parser.parse_args()
    report,columns,rows=generate(json.loads(args.evidence.read_text()),args.title)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    html_tmp=args.output.with_suffix(".html.next")
    csv_final=args.output.with_suffix(".csv")
    csv_tmp=args.output.with_suffix(".csv.next")
    html_tmp.write_text(report,encoding="utf-8")
    with csv_tmp.open("w",newline="",encoding="utf-8-sig") as f:
        output=csv.writer(f,lineterminator="\n")
        output.writerow(columns)
        output.writerows(rows)
    csv_tmp.replace(csv_final)
    html_tmp.replace(args.output)
    print(len(rows), args.output.name)


if __name__=="__main__":
    main()
