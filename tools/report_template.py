#!/usr/bin/env python3
"""复制报告三件套，或从填写后的Markdown同步生成HTML/PDF；不运行推理测试。"""
from __future__ import annotations

import argparse
import contextlib
from datetime import datetime
import hashlib
import html
import json
from pathlib import Path
import re
import shutil
import uuid

from serving_reports import Document, EXPECTED_HEADERS
from serving_render_pdf import render

HERE = Path(__file__).resolve().parent
NEUTRAL_CSS = '''body{color:#222}h1,h2,h3,h4,a,th,#sidebar a,#sidebar a.active,#menu{color:#222}
#sidebar a.active{border-color:#555}#menu{border-color:#777}th,td{border-color:#ccc}
pre{white-space:pre-wrap;overflow-wrap:anywhere;border:1px solid #ccc;padding:10px;font-size:11px}
@media print{h2{break-before:page}h3{break-after:avoid}table{font-size:7pt}pre{font-size:8pt}
#toc a{padding-top:2px;padding-bottom:2px;font-size:9pt;line-height:1.35}}
'''


def table_cells(line):
    return [html.unescape(cell.strip()) for cell in line.strip().strip('|').split('|')]


def document_from_markdown(source):
    """支持模板使用的标题、段落、表格及代码块；HTML一律转义。"""
    lines = source.splitlines()
    if not lines or not lines[0].startswith('# '):
        raise ValueError('Markdown首行必须为报告标题')
    doc = Document(lines[0][2:].strip())
    codes = []
    index = 1
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            index += 1
            continue
        if line.startswith('```'):
            code = []
            index += 1
            while index < len(lines) and not lines[index].startswith('```'):
                code.append(lines[index]); index += 1
            if index == len(lines):
                raise ValueError('代码块未闭合')
            marker = 'REPORT_CODE_' + uuid.uuid4().hex
            codes.append((marker, '\n'.join(code)))
            doc.text(marker)
        elif re.match(r'^#{2,4} ', line):
            level, title = line.split(' ', 1)
            doc.heading(title, len(level))
        elif line.startswith('#'):
            raise ValueError('正文仅支持二至四级标题')
        elif line.lstrip().startswith('|'):
            headers = table_cells(line)
            index += 1
            if index == len(lines) or not re.fullmatch(r'[| :\-]+', lines[index]):
                raise ValueError('表头缺少Markdown分隔行')
            if headers[0] == '输入长度' and headers not in EXPECTED_HEADERS:
                raise ValueError('速度表列名、顺序、单位必须与report-speed-columns.json一致')
            rows = []
            while index + 1 < len(lines) and lines[index + 1].lstrip().startswith('|'):
                index += 1
                row = table_cells(lines[index])
                if len(row) != len(headers):
                    raise ValueError('表格列数不一致；单元格中的竖线请写为&#124;')
                rows.append(row)
            doc.table(headers, rows)
        else:
            doc.text(line)
        index += 1
    if not doc.headings or doc.headings[0]['title'] != '0. 上线结论':
        raise ValueError('第一章必须为0. 上线结论')
    _, content = doc.render()
    toc_start = content.index('<nav id="toc">')
    toc_end = content.index('</nav>', toc_start) + len('</nav>')
    first_section = content.index('<section>', toc_end)
    # Place introductory text on the cover, before the printable TOC.
    # Otherwise the TOC's page break strands it on a nearly empty page.
    preface = content[toc_end:first_section]
    content = content[:toc_start] + preface + content[toc_start:toc_end] + content[first_section:]
    for marker, code in codes:
        content = content.replace('<p>' + marker + '</p>', '<pre><code>' + html.escape(code) + '</code></pre>')
    content = content.replace('</style>', NEUTRAL_CSS + '</style>')
    # Keep both navigation containers distinct for PDF and browser audits.
    for before, after in [('id="toc"', 'id="report-toc"'), ('#toc', '#report-toc'),
                          ('id="sidebar"', 'id="report-sidebar"'), ('#sidebar', '#report-sidebar')]:
        content = content.replace(before, after)
    return content


def process_dir(root):
    run = root / 'report_by_zh/_process/templates' / (datetime.now().strftime('%Y%m%d_%H%M%S') + '_' + uuid.uuid4().hex)
    run.mkdir(parents=True, exist_ok=False)
    return run


def copy_template(workflow, root, stem):
    if not re.fullmatch(r'[a-zA-Z0-9_-]+', stem):
        raise ValueError('报告名称仅接受字母、数字、下划线和短横线')
    source = HERE.parent / 'templates' / workflow
    files = [source / ('report-template.' + suffix) for suffix in ['md', 'html', 'pdf']]
    targets = [root / 'report_by_zh' / (stem + file.suffix) for file in files]
    if not all(p.is_file() for p in files) or any(p.exists() for p in targets):
        raise ValueError('模板不完整、当前分支无此模板，或目标已存在；拒绝覆盖')
    run = process_dir(root)
    copied = []
    try:
        for file, target in zip(files, targets):
            with target.open('xb') as handle:
                copied.append(target); handle.write(file.read_bytes())
    except Exception:
        for target in copied:
            target.unlink()
        raise
    (run / 'copy.json').write_text(json.dumps({'workflow': workflow, 'report_stem': stem,
        'template_sha256': {p.suffix: hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
        'model_requests_sent': 0, 'acceptance': 'not_evaluated'}, indent=2) + '\n')
    return targets[0]


def render_filled(md, root, chrome, ipc):
    md, root = md.resolve(), root.resolve()
    if not md.is_file() or md.suffix != '.md' or md.parent != root / 'report_by_zh':
        raise ValueError('Markdown须为本任务report_by_zh一级目录下的文档')
    if not ipc.resolve().is_relative_to(root):
        raise ValueError('IPC目录必须位于本任务内')
    run = process_dir(root)
    source = md.read_bytes()
    (run / 'source.md').write_bytes(source)
    output_html, output_pdf = run / 'report.html', run / 'report.pdf'
    output_html.write_text(document_from_markdown(source.decode('utf-8')), encoding='utf-8')
    with (run / 'renderer.log').open('w') as log, contextlib.redirect_stdout(log):
        render(output_html, output_pdf, run / 'renderer', chrome, [], ipc)
    if md.read_bytes() != source:
        raise ValueError('渲染期间Markdown已变化；保留旧交付，请按当前源重新渲染')
    for target in [md.with_suffix('.html'), md.with_suffix('.pdf')]:
        if target.exists():
            shutil.copyfile(target, run / ('previous' + target.suffix))
    # A failed renderer leaves the previous published pair intact.
    for file in [output_html, output_pdf]:
        target = md.with_suffix(file.suffix)
        temporary = target.with_name('.' + target.name + '.' + uuid.uuid4().hex)
        shutil.copyfile(file, temporary); temporary.replace(target)
    (run / 'source.json').write_text(json.dumps({'md_sha256': hashlib.sha256(source).hexdigest(),
        'model_requests_sent': 0, 'acceptance': 'not_evaluated',
        'scope': 'document rendering only; numerical audit and full-page review required'}, indent=2) + '\n')
    return md.with_suffix('.pdf')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['copy', 'render'])
    parser.add_argument('--workflow', choices=['day0', 'best'])
    parser.add_argument('--task-root', type=Path, required=True)
    parser.add_argument('--stem')
    parser.add_argument('--md', type=Path)
    parser.add_argument('--chrome', type=Path)
    parser.add_argument('--ipc-dir', type=Path)
    args = parser.parse_args()
    try:
        root = args.task_root.resolve()
        if args.action == 'copy':
            if not args.workflow: parser.error('copy需要--workflow')
            print(copy_template(args.workflow, root, args.stem or args.workflow + '-test-report'))
        else:
            if not args.md or not args.chrome: parser.error('render需要--md和--chrome')
            print(render_filled(args.md, root, args.chrome.resolve(), (args.ipc_dir or root / 'tmp').resolve()))
    except (ValueError, OSError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
