#!/usr/bin/env python3
"""记录Day0主要阶段的实际起止时间，按分钟汇总；不执行部署或授予验收信用。"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
from pathlib import Path
import re
import os
import uuid


LABELS = {
    'model-download': '模型下载', 'preflight': '环境／镜像准备与预检',
    'deployment': '模型启动至真实服务就绪', 'api': 'API与真实Claude客户端验收',
    'launch-tests': '上线结论依赖测试', 'standard-cache-speed': '100000／768缓存速度测试',
    'steady-load': 'C261稳态测试', 'replay': 'C351三小时回放',
    'image-admission': '图片能力与限流测试', 'speed-matrix': '其余速度矩阵',
    'stability-1200': '1200样本稳定性', 'audit': '独立审核', 'report-delivery': '报告与交付',
}
HEADERS = ['阶段／轮次', '开始时间（UTC）', '结束时间（UTC）', '耗时（分钟）', '状态', '证据']


def timestamp(value=None):
    date = datetime.fromisoformat(value.replace('Z', '+00:00')) if value else datetime.now(timezone.utc)
    if date.tzinfo is None or date.utcoffset() is None:
        raise ValueError('时间必须带时区；不可猜测历史时间')
    return date.astimezone(timezone.utc).isoformat(timespec='microseconds')


def minutes(seconds):
    # 原始秒数保留；展示到整数分钟，短于一分钟明确标注。
    return '<1' if seconds < 60 else int(seconds / 60 + .5)


def evidence(root, value):
    if not value:
        return None
    path = (root / value).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError('证据必须是任务目录内已有的文件')
    checksum = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            checksum.update(block)
    return {'path': str(path.relative_to(root)), 'sha256': checksum.hexdigest()}


def rows_from_events(events):
    rows = {}
    for event in events:
        key = (event['stage'], event['attempt'])
        if event['action'] in ('start', 'reuse'):
            if key in rows:
                raise ValueError('阶段／轮次重复，不能覆盖历史')
            rows[key] = dict(stage=key[0], attempt=key[1], label=event['label'],
                started_at=event['time'] if event['action'] == 'start' else None,
                finished_at=None, observed_at=event['time'], duration_seconds=None,
                duration_minutes=None, status='running' if event['action'] == 'start' else 'reused',
                evidence=[event['evidence']] if event.get('evidence') else [])
        elif event['action'] == 'finish':
            if key not in rows or rows[key]['status'] != 'running':
                raise ValueError('结束事件缺少唯一未结束的开始事件')
            row = rows[key]
            seconds = (datetime.fromisoformat(event['time']) - datetime.fromisoformat(row['started_at'])).total_seconds()
            if seconds < 0:
                raise ValueError('结束时间早于开始时间')
            row.update(finished_at=event['time'], duration_seconds=seconds,
                       duration_minutes=minutes(seconds), status=event['status'])
            if event.get('evidence'):
                row['evidence'].append(event['evidence'])
        else:
            raise ValueError('未知耗时事件')
    return list(rows.values())


def record(root, action, stage, attempt=1, label=None, at=None, status='completed', proof=None):
    root = Path(root).resolve()
    if not re.fullmatch(r'[a-z][a-z0-9_-]{0,79}', stage) or stage == 'download-to-ready' or type(attempt) is not int or attempt < 1:
        raise ValueError('阶段ID或轮次不合法')
    if action not in ('start', 'finish', 'reuse') or status not in ('completed', 'failed', 'interrupted'):
        raise ValueError('动作或状态不合法')
    attached = evidence(root, proof)
    if (action in ('finish', 'reuse') or at) and attached is None:
        raise ValueError('结束、复用或补录历史时间必须引用原始证据')
    directory = root / 'timing'
    directory.mkdir(parents=True, exist_ok=True)
    journal = directory / 'day0-stage-events.jsonl'
    event = dict(schema='day0_stage_timing_v1', workflow='day0', action=action,
                 stage=stage, attempt=attempt, label=label or LABELS.get(stage, stage),
                 time=timestamp(at), recorded_at=timestamp(), status=status, evidence=attached)
    with (directory / 'day0-stage-events.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        existing = [json.loads(line) for line in journal.read_text().splitlines() if line.strip()] if journal.exists() else []
        rows_from_events(existing + [event])
        with journal.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(event, ensure_ascii=False, allow_nan=False) + '\n')
            stream.flush(); os.fsync(stream.fileno())
    return event


def summarize(root):
    root = Path(root).resolve()
    journal = root / 'timing/day0-stage-events.jsonl'
    if journal.exists():
        with (journal.parent / 'day0-stage-events.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_SH)
            source = journal.read_bytes()
        events = [json.loads(line) for line in source.decode('utf-8').splitlines() if line.strip()]
    else:
        source, events = None, []
    for event in events:
        if event.get('evidence') and evidence(root, event['evidence']['path']) != event['evidence']:
            raise ValueError('耗时证据已改变；保留原始记录并先核查')
    rows = rows_from_events(events)
    # 用成功部署的真实就绪点计算跨度，包含下载后等待、预检及失败尝试。
    deployed = sorted((row for row in rows if row['stage'] == 'deployment' and row['status'] == 'completed'),
                      key=lambda row: row['finished_at'])
    if deployed:
        ready = deployed[0]
        downloads = [row for row in rows if row['stage'] == 'model-download' and row['status'] == 'completed'
                     and row['finished_at'] <= ready['finished_at']]
        if downloads:
            download = max(downloads, key=lambda row: row['finished_at'])
            start = download['finished_at']
            seconds = (datetime.fromisoformat(ready['finished_at']) - datetime.fromisoformat(start)).total_seconds()
            rows.append(dict(stage='download-to-ready', attempt=ready['attempt'], label='下载完成→真正成功部署',
                started_at=start, finished_at=ready['finished_at'], duration_seconds=seconds,
                duration_minutes=minutes(seconds), status='completed', evidence=download['evidence'] + ready['evidence']))
    recorded = {row['stage'] for row in rows}
    for stage, label in {**LABELS, 'download-to-ready': '下载完成→真正成功部署'}.items():
        if stage not in recorded:
            rows.append(dict(stage=stage, attempt=None, label=label, started_at=None, finished_at=None,
                             duration_seconds=None, duration_minutes=None, status='unrecorded', evidence=[]))
    return dict(schema='day0_stage_timing_summary_v1', workflow='day0', reported_at=timestamp(),
                journal_sha256=hashlib.sha256(source).hexdigest() if source is not None else None,
                clock='UTC wall time; includes waits/pauses; overlapping rows must not be summed',
                acceptance='timing records only; readiness and test results require independent evidence audit', rows=rows)


def markdown(summary):
    def cell(value):
        return '' if value is None else str(value).replace('|', '&#124;').replace('\n', ' ')
    lines = ['| ' + ' | '.join(HEADERS) + ' |', '| ' + ' | '.join(['---'] * len(HEADERS)) + ' |']
    for row in summary['rows']:
        sources = '; '.join(item['path'] + ' @' + item['sha256'][:12] for item in row['evidence'])
        values = [row['label'] + ('／' + str(row['attempt']) if row['attempt'] is not None else ''), row['started_at'], row['finished_at'],
                  row['duration_minutes'], row['status'], sources]
        lines.append('| ' + ' | '.join(map(cell, values)) + ' |')
    return '\n'.join(lines) + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['start', 'finish', 'reuse', 'report'])
    parser.add_argument('--task-root', type=Path, required=True)
    parser.add_argument('--stage')
    parser.add_argument('--attempt', type=int, default=1)
    parser.add_argument('--label')
    parser.add_argument('--at', help='仅凭原始证据补录带时区的ISO8601时间')
    parser.add_argument('--status', choices=['completed', 'failed', 'interrupted'], default='completed')
    parser.add_argument('--evidence', type=Path)
    parser.add_argument('--report-md', type=Path, help='更新正式MD中唯一的1.4主要阶段耗时小节')
    args = parser.parse_args()
    try:
        root = args.task_root.resolve()
        if args.action != 'report':
            if not args.stage:
                parser.error('记录事件需要--stage')
            result = record(root, args.action, args.stage, args.attempt, args.label, args.at, args.status, args.evidence)
        else:
            result = summarize(root)
            directory = root / 'timing'; directory.mkdir(parents=True, exist_ok=True)
            (directory / 'day0-stage-summary.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
            table = markdown(result)
            (directory / 'day0-stage-summary.md').write_text(table)
            if args.report_md:
                target = args.report_md.resolve()
                if target.parent != root / 'report_by_zh' or target.suffix != '.md':
                    raise ValueError('报告必须是任务report_by_zh一级目录内的MD')
                source = target.read_text()
                pattern = r'(?ms)(^### 1\.4 主要阶段耗时\n).*?(?=^#{2,3} |\Z)'
                updated, count = re.subn(pattern, lambda match: match[1] + '\n' + table + '\n'
                    + '耗时按墙钟计入等待与暂停，分钟四舍五入，不足一分钟记<1；并行及跨度行不能相加。复用、进行中或缺失的时长留空。原件见timing目录，时间记录不替代验收证据。\n\n', source)
                if count != 1:
                    raise ValueError('报告必须有且仅有一个1.4主要阶段耗时小节')
                temporary = target.with_name('.' + target.name + '.' + uuid.uuid4().hex)
                temporary.write_text(updated); temporary.replace(target)
        print(json.dumps(result, ensure_ascii=False))
    except (ValueError, KeyError, OSError, json.JSONDecodeError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
