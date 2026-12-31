"""Generate the standalone measured sweeps and first-over endpoints from the release ledger."""
import csv
import json
import os
from pathlib import Path
from release_grid import build, make_page, tag
from report_view import get


def fmt(x):
    return '—' if x is None else str(x)


def main():
    root=Path(__file__).resolve().parent
    dest=root/'results'
    top=build(root)
    result=make_page(top)
    profiles=top['all']
    header=["来源","输入 token","目标命中 %","实测命中 %","并发","成功","平均 TTFT 秒","平均 TPOT 毫秒","两均值","缓存校验","输出 token/s","回执 SHA256","档名","超标项"]
    stage=dest/'SLO并发遍历.csv.next'
    with stage.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f,lineterminator='\n')
        w.writerow(header)
        for m in profiles:
            w.writerow(["基础" if m['source']=="matrix" else "整数补点" if m["profile"] in get("integer-edges")["profiles"] else "已归档扩展",
                     m["n"],round(100*m["rate"]),100*m["hit"],m["c"],m["success"],m["ttft"],m["tpot"],
                     "通过"if m["latency_slo_pass"]else "超标","符合"if m["hit_check"]else"偏离",m["out_s"],m["requests_sha256"],m["profile"],tag(m)])
    stage.replace(dest/'SLO并发遍历.csv')
    (dest/'SLO并发遍历.html').write_text(result)
    (dest/'SLO并发遍历.csv').chmod(0o644)
    (dest/'SLO并发遍历.html').chmod(0o644)
    text=['# SLO 并发遍历：逐整数二分','',
          f"21 组、{len(profiles)} 个实测档、{top['volume']:,} 条成功。{top['qualified']} 档满足两项均值约束。20 组测到相邻整数通过与超标档，另一组单路已超标。",'',
          '| 输入 | 零命中 | 80% 目标 | 95% 目标 |',
          '|---:|---:|---:|---:|']
    text.insert(1,"\n[上线测试报告](GLM-5.4上线测试报告.html) · [全部观测](SLO并发遍历.csv) · [整数边界](slo-edges.csv)")
    for row in top['summary']:
        text.append('| '+' | '.join(row)+' |')
    text.extend(['','前为最高实测通过并发，后为相邻更高超标并发。输出固定 256 token。零命中 256K 单路平均首字 11.095 秒。单路超标的组合从 1 路到实测上限均未达标。','',
                 '## 二分可复算性','',
                 '先测 147 个基础档，随后 96 档补测将初始边界收窄。整数二分把每组最高达标作为下界、最低超标作为上界，逐次实测两个端点之和除 2 后向下取整的实际并发。达标更新下界，时延超标更新上界，直至只差 1 路。若全部达标则扩点，达到设备探测上限仍未超标时只报最高已测。单路失败保留单路行，无效数据和非单调组需人工复核。','',
                 '| 输入 | 目标 | 原区间 | 后续二分路径 | 最终并发 | 限制条件 |',
                 '|---:|---:|---:|---|---:|---|'])
    for r in top['trace']:
        text.append('| '+' | '.join(str(x)for x in r)+' |')
    text+=['','## 明细与口径','',
         '- [独立 HTML 遍历报告](SLO并发遍历.html)　[逐档均值 CSV](SLO并发遍历.csv)　[21 组边界 CSV](slo-edges.csv)　[二分前后、派发次序及种子](integer-edges.json)。',
         '- 每个用户线程在档内做 3 次闭环调用，3 × 并发条成功记录。1K 代表 1,024 token，目标 80%、95% 在 1K 实测 75% 和 93.75%。命中校验容差为 0.5 个百分点与 256 token 比例取大。命中和回执完整性为数据有效前提。',
         '- 通过档要求请求等权 Mean-TTFT ≤ 10 秒且 Mean-TPOT ≤ 50 毫秒。数值使用未四舍五入的浮点数，百分位数不参与判定。全部记录含排空，吞吐为按完整计时计算的输出 token/s。只对既定输入和命中假设有效。',
         '- [同刻配对监控](matrix-scheduling.json) 与 [实测点位](speed-walk.json) 使用 profile 字段关联。运行 python3 -B check_integer_grid.py 和 python3 -B check_slo.py 复查顺序、均值判定、监控样本和逐个相邻档。',
         '- 256K、80% 的旧 48 路档曾限在途 32，时间包含入口排队，过程见 [命中偏差](replay-journey.md)。本轮的相邻档按默认入口回放。',
         '- 固定 100K 复验在 [正式回执](acceptance-sharded.md)，AgentX 在 [根会话二分](agentx-integer.md)。C140 仅做承压与稳定记录，保留原始均值。','']
    (dest/'speed-walk.md').write_text('\n'.join(text))
    print(len(profiles), top["volume"], top['qualified'])


if __name__=='__main__':
    main()
