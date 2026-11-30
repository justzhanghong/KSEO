"""用本地Chromium的私有CDP pipe生成带原生书签/链接/页码的PDF；仅用标准库。"""
from __future__ import annotations
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import select
import signal
import subprocess
import sys
import time


def open_outline_sidebar(content):
    """为Chromium传统xref输出追加Catalog更新，默认显示原生左侧书签。

    不重写页面、字体、链接或书签对象；遇到未知PDF格式明确失败。
    """
    if not content.startswith(b'%PDF-'):
        raise ValueError('输入不是PDF')
    final = re.search(rb'startxref\s+(\d+)\s+%%EOF\s*$', content)
    if not final:
        raise ValueError('PDF缺少完整xref终结记录')
    previous = int(final[1])
    tail = content[previous:]
    if not tail.startswith(b'xref\n') and not tail.startswith(b'xref\r\n'):
        raise ValueError('仅支持Chromium传统xref表，不猜测压缩xref格式')
    trailer = re.search(rb'\btrailer\s*<<(.*?)>>\s*startxref', tail, re.S)
    if not trailer or re.search(rb'/(?:Encrypt|XRefStm)\b', trailer[1]):
        raise ValueError('PDF trailer格式未知或加密，不能设置目录栏')
    root = re.search(rb'/Root\s+(\d+)\s+(\d+)\s+R\b', trailer[1])
    size = re.search(rb'/Size\s+(\d+)\b', trailer[1])
    if not root or not size or int(size[1]) <= int(root[1]):
        raise ValueError('PDF缺少有效Catalog引用或Size')
    number, generation = int(root[1]), int(root[2])
    lines = tail.splitlines()
    index, position = 1, None
    while index < len(lines) and lines[index].strip() != b'trailer':
        section = re.fullmatch(rb'(\d+)\s+(\d+)\s*', lines[index])
        if not section:
            raise ValueError('PDF xref分段格式未知')
        first, count = int(section[1]), int(section[2])
        if index + count >= len(lines):
            raise ValueError('PDF xref不完整')
        if first <= number < first + count:
            entry = re.fullmatch(rb'(\d{10})\s+(\d{5})\s+n\s*', lines[index + 1 + number - first])
            if not entry or int(entry[2]) != generation:
                raise ValueError('Catalog xref引用无效')
            position = int(entry[1])
            break
        index += count + 1
    if position is None or not 0 <= position < previous:
        raise ValueError('当前xref未提供有效Catalog位置')
    start = re.match(str(number).encode() + b' ' + str(generation).encode() + rb' obj\s*', content[position:])
    end = content.find(b'\nendobj', position)
    if not start or end < position:
        raise ValueError('Catalog对象边界无效')
    catalog = content[position + start.end():end].strip()
    if (not catalog.startswith(b'<<') or not catalog.endswith(b'>>') or b'\nstream' in catalog or
            not re.search(rb'/Type\s*/Catalog\b', catalog) or
            not re.search(rb'/Outlines\s+\d+\s+\d+\s+R\b', catalog)):
        raise ValueError('PDF没有可用的原生书签Catalog')
    mode = re.search(rb'/PageMode\s*/([A-Za-z0-9]+)\b', catalog)
    if mode and mode[1] == b'UseOutlines':
        return content
    if mode:
        catalog = catalog[:mode.start()] + b'/PageMode /UseOutlines' + catalog[mode.end():]
    elif b'/PageMode' in catalog:
        raise ValueError('Catalog PageMode不是受支持的名称值')
    else:
        catalog = b'<< /PageMode /UseOutlines\n' + catalog[2:]
    result = content + b'\n'
    offset = len(result)
    result += f'{number} {generation} obj\n'.encode() + catalog + b'\nendobj\n'
    xref = len(result)
    result += f'xref\n{number} 1\n{offset:010d} {generation:05d} n \ntrailer\n<<'.encode()
    inherited = re.sub(rb'/Prev\s+\d+\b', b'', trailer[1])
    result += inherited + f'\n/Prev {previous}>>\nstartxref\n{xref}\n%%EOF\n'.encode()
    return result


class Pipe:
    def __init__(self, chrome, work, args, ipc_dir):
        incoming, self.writer = os.pipe()
        self.reader, outgoing = os.pipe()
        self.buffer = b''
        self.counter = 0
        self.session = None
        self.work = work
        launcher = 'import os,sys; a,b=int(sys.argv[1]),int(sys.argv[2]);os.dup2(a,3);os.dup2(b,4);[os.close(f) for f in (a,b) if f not in (3,4)];os.execv(sys.argv[3],sys.argv[3:])'
        argv = [sys.executable, '-c', launcher, str(incoming), str(outgoing), str(chrome), '--headless=new', '--remote-debugging-pipe',
                '--no-first-run', '--no-default-browser-check', '--disable-gpu', '--user-data-dir=' + str(work / 'profile'),
                '--disk-cache-dir=' + str(work / 'cache'), '--crash-dumps-dir=' + str(work / 'crash'), *args, 'about:blank']
        self.log = (work / 'chromium.log').open('wb')
        try:
            self.process = subprocess.Popen(argv, pass_fds=(incoming, outgoing), stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log,
                start_new_session=True, env={**os.environ, 'TMPDIR': str(ipc_dir)})
        finally:
            os.close(incoming)
            os.close(outgoing)
        (work / 'process.json').write_text(json.dumps(dict(pid=self.process.pid, argv_sha256=hashlib.sha256(json.dumps(argv).encode()).hexdigest(), cleanup_scope='own process group only'), indent=2) + '\n')

    def call(self, method, params=None, session=True):
        self.counter += 1
        message = dict(id=self.counter, method=method, params=params or {})
        if session and self.session:
            message['sessionId'] = self.session
        payload = json.dumps(message).encode() + b'\0'
        while payload:
            written = os.write(self.writer, payload)
            payload = payload[written:]
        deadline = time.monotonic() + 120
        while True:
            while b'\0' not in self.buffer:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not select.select([self.reader], [], [], max(0, remaining))[0]:
                    raise TimeoutError('Chromium CDP响应超时；保留进程日志')
                part = os.read(self.reader, 1048576)
                if not part:
                    raise RuntimeError('Chromium pipe提前关闭；见chromium.log')
                self.buffer += part
            item, self.buffer = self.buffer.split(b'\0', 1)
            response = json.loads(item)
            if response.get('id') == self.counter:
                if 'error' in response:
                    raise RuntimeError('Chromium CDP错误：' + json.dumps(response['error']))
                return response.get('result', {})

    def close(self):
        os.close(self.writer)
        os.close(self.reader)
        if self.process.poll() is None:
            os.killpg(self.process.pid, signal.SIGTERM)
            try:
                self.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                os.killpg(self.process.pid, signal.SIGKILL)
                self.process.wait(timeout=15)
        self.log.close()


def render(html, pdf, work, chrome, chrome_args, ipc_dir):
    if not html.is_file() or pdf.exists() or work.exists():
        raise ValueError('输入HTML必须存在，PDF和过程目录须为新的任务内路径')
    # Chromium 的单例 Unix socket 位于 TMPDIR，深层归档目录会超过 Linux 路径限制。
    if len(str(ipc_dir).encode()) + len('/com.google.Chrome.XXXXXX/SingletonSocket') > 107:
        raise ValueError('Chromium IPC目录过长；请在任务根内指定较短的 --ipc-dir')
    ipc_dir.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True)
    browser = Pipe(chrome, work, chrome_args, ipc_dir)
    proof = dict(passed=False, html_sha256=hashlib.sha256(html.read_bytes()).hexdigest())
    try:
        proof['browser'] = browser.call('Browser.getVersion', session=False)
        target = browser.call('Target.createTarget', dict(url='about:blank'), session=False)['targetId']
        browser.session = browser.call('Target.attachToTarget', dict(targetId=target, flatten=True), session=False)['sessionId']
        browser.call('Page.enable')
        browser.call('Runtime.enable')
        browser.call('Page.navigate', dict(url=html.as_uri()))
        ready = False
        for _ in range(120):
            state = browser.call('Runtime.evaluate', dict(expression="document.readyState==='complete'&&document.fonts.status==='loaded'&&[...document.images].every(image=>image.complete&&image.naturalWidth>0)", returnByValue=True))
            if state.get('result', {}).get('value') is True:
                ready = True
                break
            time.sleep(.25)
        if not ready:
            raise RuntimeError('HTML字体或图片未就绪，不导出空白PDF')
        result = browser.call('Runtime.evaluate', dict(expression="typeof preparePrintTables==='function'?preparePrintTables():[]", returnByValue=True))
        if result.get('exceptionDetails') or not isinstance(result.get('result', {}).get('value'), list):
            raise RuntimeError('打印表格分段核验失败')
        proof['print_layout'] = result['result']['value']
        data = browser.call('Page.printToPDF', dict(printBackground=True, preferCSSPageSize=True, displayHeaderFooter=True,
            generateDocumentOutline=True, generateTaggedPDF=True, headerTemplate='<span></span>',
            footerTemplate='<div style="font-size:8px;width:100%;text-align:center;color:#667">第 <span class="pageNumber"></span> / <span class="totalPages"></span> 页</div>'))
        content = base64.b64decode(data['data'])
        if not content.startswith(b'%PDF-'):
            raise RuntimeError('Chromium没有返回PDF')
        proof['chromium_pdf_sha256'] = hashlib.sha256(content).hexdigest()
        content = open_outline_sidebar(content)
        pdf.write_bytes(content)
        proof.update(passed=True, pdf_sha256=hashlib.sha256(content).hexdigest(), outline='native Chromium document outline',
            page_mode='UseOutlines', sidebar='native PDF bookmark pane requested on open',
            navigation_scope='保留HTML内部链接，页脚使用实际分页；导航/全部页视觉验收须另行完成')
    finally:
        browser.close()
        proof['owned_browser_stopped'] = browser.process.poll() is not None
        (work / 'render.json').write_text(json.dumps(proof, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(proof, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--html', type=Path, required=True)
    parser.add_argument('--pdf', type=Path, required=True)
    parser.add_argument('--work-dir', type=Path, required=True)
    parser.add_argument('--chrome', type=Path, required=True)
    parser.add_argument('--ipc-dir', type=Path, required=True)
    parser.add_argument('--chrome-arg', action='append', default=[])
    args = parser.parse_args()
    render(args.html.resolve(), args.pdf.resolve(), args.work_dir.resolve(), args.chrome.resolve(), args.chrome_arg, args.ipc_dir.resolve())


if __name__ == '__main__':
    main()
