from pathlib import Path
from html import escape
import csv
import json
from datetime import datetime
import statistics as st

home=Path(__file__).resolve().parent
out=home/'results'
get=lambda name:json.loads((out/(name+'.json')).read_text())
html_escape=lambda s:escape(str(s),quote=True)
def html_table(cap,head,rows):
    def make(tag,vals):
        return '<tr>'+''.join('<'+tag+(' scope="col"'if tag=='th'else ' scope="row"'if tag=='row'else '')+'>'+html_escape(x)+'</'+tag+'>'for x in vals)+'</tr>'
    types=lambda row:'<tr><th scope="row">'+html_escape(row[0])+'</th>'+''.join('<td>'+html_escape(v)+'</td>'for v in row[1:])+'</tr>'
    return '<div class="table-wrap" role="region" tabindex="0" aria-label="'+html_escape(cap)+'"><table><caption>'+html_escape(cap)+'</caption><thead>'+make('th',head)+'</thead><tbody>'+''.join(types(row) for row in rows)+'</tbody></table></div>'

def section_labels(groups):
    return ''.join(f'<a class="depth-{i.count("-")+2}" href="#sec-{i}"><span class="nav-num">{key}</span><span class="nav-title">{html_escape(title)}</span></a>'for i,key,title in groups)


def page(title,sub,sections,content):
    anchors=section_labels(sections)
    css=(home/'assets/report.css').read_text()
    js=(home/'assets/report.js').read_text()
    output=['<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>'+html_escape(title)+'</title><style>'+css+"""
    .nav-num{min-width:0}#report-sidebar{overscroll-behavior:contain}.nav-title{min-width:0}
    table{font-size:15px;line-height:1.55;font-variant-numeric:tabular-nums}caption{font-size:15px;text-align:left;font-weight:600;line-height:1.65;padding:12px 0}
    .table-wrap table td,.table-wrap table th{text-align:right;padding:8px 10px;overflow-wrap:anywhere}
    .table-wrap table th:first-child,.table-wrap table td:first-child{text-align:left}thead th{background:#f0f2f4}tbody th{background:transparent;color:#363636}
    .table-wrap table tr:hover{background:#fff5ea}.reading,.method,.body-note{max-width:760px;margin:12px auto}
    .topic{margin-bottom:38px;min-width:0}.topic h2,.topic h3{scroll-margin-top:30px}
    .source-note a{color:#43587e}.source-note{color:#615c55}h1,h2,h3{overflow-wrap:anywhere}
    .nav-num{font-size:13px}.finding strong{color:#844110}.key{font-size:16px}.risk{color:#a62520;font-weight:700}
    .table-wrap{overscroll-behavior-x:contain;height:auto;max-height:none}.table-wrap table{min-width:590px}
    @media(max-width:899px){#main{margin-left:0;padding:54px 14px 44px}article[id]{scroll-margin-top:62px}h2,h3{scroll-margin-top:60px!important}p,li{text-align:left}}
    @media print{.table-wrap table{min-width:0!important;width:100%!important;font-size:8pt;table-layout:auto}article{break-inside:auto!important;page-break-inside:auto!important}h3,h2,h4,caption{break-after:avoid}thead{display:table-header-group}tr{break-inside:avoid}.table-wrap{overflow:visible!important}td,th{font-size:8pt;line-height:1.4;padding:4px 3px!important;white-space:normal}.source-note{font-size:9pt}.topic{margin-bottom:16pt}p{line-height:1.69}}
    </style></head><body><a class="skip" href="#main">跳到正文</a><button id="menu" aria-controls="report-sidebar" aria-expanded="false" type="button">目录</button><nav id="report-sidebar" aria-label="章节导航"><div class="side-brand">"""+html_escape(title.split(' · ')[0])+'</div>'+anchors+'</nav><main id="main"><header><h1>'+html_escape(title)+'</h1><p class="subtitle">'+html_escape(sub)+'</p></header>']
    for i,key,title in sections:
        level=min(4,i.count("-")+2)
        output.append(f'<article class="topic" id="sec-{i}"><h{level}>{key}　{html_escape(title)}</h{level}>')
        output.append(content[i])
        output.append("</article>")
    output.append('</main><script>'+js+'</script></body></html>')
    assert set(content)=={u for u,_,_ in sections}
    return ''.join(output)

def para(s):
    return '<p>'+s+'</p>'

def note(s):
    return '<p class="source-note">'+s+'</p>'


def refs(*pairs):
    return '<p class="source-note">依据　'+'　'.join('<a href="'+u+'">'+k+'</a>' for k,u in pairs)+'</p>'


def rating(n):
    return '<strong class="evidence-rating" aria-label="证据完整度 '+str(n)+' 分，满分 5 分">'+("★"*n+"☆"*(5-n))+f' {n}/5</strong>'


def intro(s):
    return '<div class="finding"><strong>'+s+'</strong></div>'


def pretty(x):
    if x is None:
        return '无'
    return f'{x:.3f}'


def link_pairs(xs):
    entries={}
    for x in xs:
        valid=x['qualified']
        grade='通过' if valid else '超标'
        entries[x['profile']]=[str(x['n']//1024)+'K',f"{x['rate']:.0%}",x['c'],x['success'],f"{x['hit']:.3%}",pretty(x['ttft']),pretty(x['tpot']),f"{x['out_s']:.1f}",grade]
    return entries
