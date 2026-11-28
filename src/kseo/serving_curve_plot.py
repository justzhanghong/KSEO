"""把已独立审计的最终曲线点绘为SVG；仅校验呈现一致性，不授予实测信用。"""
from __future__ import annotations

import argparse
import html
import json
import math
import re
from pathlib import Path

from .serving_curve import scan_has_technical_failure
from .util import KSEOError


def checked_points(evidence):
    """原件及审计器的复核由报告consumer完成，绘图不访问模型或修改证明。"""
    if (evidence.get('kind') not in ('measured', 'measured_partial')
            or evidence.get('measurement_verified') is not True
            or not isinstance(evidence.get('points'), list) or not evidence['points']):
        raise KSEOError('曲线图只接受非空的已独立核验实测点；CPU数值不能升级为实测')
    points = sorted(evidence['points'], key=lambda p: p['statistics']['concurrency'])
    identities, epochs, concurrencies = set(), set(), set()
    for point in points:
        stats = point['statistics']
        c, g = stats['concurrency'], stats['gpu_count']
        if (type(c) is not int or c < 4 or c % 4 or c in concurrencies
                or type(g) is not int or g < 1 or stats['window_seconds'] != 1200
                or stats.get('measurement_verified') is not True):
            raise KSEOError('每并发只保留一个1200秒有效点，最小4网格且GPU数须明确')
        identity = point['identity']
        if (identity.get('workflow') != 'best' or identity.get('active_gpu_count') != g
                or len(set(identity.get('gpu_uuids', []))) != g):
            raise KSEOError('曲线GPU分母与实际部署身份不符')
        identities.add(json.dumps(identity, sort_keys=True, separators=(',', ':')))
        epoch = point.get('cache_epoch')
        if not isinstance(epoch, str) or not epoch or epoch in epochs:
            raise KSEOError('逐点冷缓存epoch必须明确且独立')
        if any(not re.fullmatch(r'[0-9a-f]{64}', point.get(key, {}).get('sha256', ''))
               for key in ('point_audit', 'report_independent_audit')):
            raise KSEOError('缺少原独立审计与报告复核的摘要；绘图不能替代两者')
        for name in ('total_tpgs', 'p90_full_request_seconds_per_output_token',
                     'p90_interactivity_tokens_s_user', 'p90_ttft_seconds', 'p90_tpot_ms'):
            value = stats[name]
            if value is None and name != 'total_tpgs':
                continue
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise KSEOError('曲线指标必须为有限非负值，缺失延迟不得填0')
        ratio, x = (stats[name] for name in
                    ('p90_full_request_seconds_per_output_token', 'p90_interactivity_tokens_s_user'))
        if ((x is None) != (ratio is None or ratio == 0)
                or x is not None and not math.isclose(x, 1 / ratio, rel_tol=1e-12, abs_tol=0)):
            raise KSEOError('横轴须为完整E2E/实际输出P90的倒数，不能使用TPOT倒数')
        ttft, tpot = stats['p90_ttft_seconds'], stats['p90_tpot_ms']
        slo = ttft is not None and tpot is not None and ttft <= 10 and tpot <= 50
        if type(stats['latency_slo_pass']) is not bool or stats['latency_slo_pass'] != slo:
            raise KSEOError('SLO标签与P90 TTFT/TPOT原值不符')
        concurrencies.add(c)
        epochs.add(epoch)
    if len(identities) != 1:
        raise KSEOError('不同部署、版本或GPU规模的点必须分图，不能混合')
    return points


def render_svg(evidence):
    """按并发升序连线，不排序横轴、不平滑、不补缺失点或推测饱和边界。"""
    points = checked_points(evidence)
    visible = [p for p in points if p['statistics']['p90_interactivity_tokens_s_user'] is not None]
    missing = [p['statistics']['concurrency'] for p in points if p not in visible]
    x_max = max((p['statistics']['p90_interactivity_tokens_s_user'] for p in visible), default=1) * 1.12
    y_max = max((p['statistics']['total_tpgs'] for p in visible), default=1) * 1.12 or 1
    left, top, width, height = 105, 100, 830, 385
    xy = lambda s: (left + width * s['p90_interactivity_tokens_s_user'] / x_max,
                    top + height * (1 - s['total_tpgs'] / y_max))
    esc = html.escape
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 650" role="img" aria-labelledby="curve-title curve-desc">',
             '<title id="curve-title">TPGS–Interactivity: final cold-cache points</title>',
             '<desc id="curve-desc">Connections follow ascending concurrency, never interactivity. '
             'X is the inverse P90 of full request seconds per actual output token; '
             'Y counts only tokens completed inside the fixed 1200-second window per actual GPU. '
             'Missing coordinates are not plotted. This figure does not grant measurement or production acceptance.</desc>',
             '<style>text{font-family:Arial,sans-serif;fill:#263746;font-size:13px}.grid{stroke:#dce3e9}.axis{stroke:#516477}.label{font-size:12px;paint-order:stroke;stroke:white;stroke-width:3px}</style>',
             '<rect width="1000" height="650" fill="white"/>',
             '<text x="105" y="30" font-size="19">TPGS–Interactivity | 20-minute cold-cache points</text>',
             '<circle cx="112" cy="62" r="5" fill="#1769aa"/><text x="125" y="67">SLO pass</text>',
             '<path d="M260,57l10,10m0,-10l-10,10" stroke="#bb2839" stroke-width="2"/><text x="282" y="67">SLO / admission limit</text>',
             '<rect x="527" y="57" width="10" height="10" fill="#ad6500"/><text x="545" y="67">Technical failure; review required</text>']
    metadata = dict(scope='presentation only; upstream independent audits required',
                    concurrency_order=[p['statistics']['concurrency'] for p in points],
                    unplottable_concurrencies=missing,
                    point_audit_sha256=[p['point_audit']['sha256'] for p in points])
    parts.append('<metadata>' + esc(json.dumps(metadata, sort_keys=True)) + '</metadata>')
    for index in range(6):
        fraction = index / 5
        x, y = left + width * fraction, top + height * (1 - fraction)
        parts += [f'<line class="grid" x1="{left}" y1="{y:.2f}" x2="{left+width}" y2="{y:.2f}"/>',
                  f'<text x="{left-12}" y="{y+5:.2f}" text-anchor="end">{fraction*y_max:.2f}</text>',
                  f'<line class="grid" x1="{x:.2f}" y1="{top}" x2="{x:.2f}" y2="{top+height}"/>',
                  f'<text x="{x:.2f}" y="{top+height+25}" text-anchor="middle">{fraction*x_max:.2f}</text>']
    parts += [f'<path class="axis" d="M{left},{top}v{height}h{width}" fill="none"/>',
              '<text x="520" y="550" text-anchor="middle">P90 interactivity (tokens / user / second), including TTFT</text>',
              '<text transform="translate(23,292) rotate(-90)" text-anchor="middle">Total TPGS (input + output tokens / GPU / second)</text>']
    # A missing/technical point breaks the line instead of inventing a bridge.
    segment = []
    def flush():
        if len(segment) > 1:
            coordinates = ' '.join(f'{x:.2f},{y:.2f}' for x, y in segment)
            parts.append(f'<polyline data-order="concurrency" points="{coordinates}" fill="none" stroke="#7e8d9b" stroke-width="1.8"/>')
        segment.clear()
    for point in points:
        stats = point['statistics']
        if stats['p90_interactivity_tokens_s_user'] is None or scan_has_technical_failure(stats):
            flush()
        else:
            segment.append(xy(stats))
    flush()
    labels = []
    for point in visible:
        stats = point['statistics']; x, y = xy(stats); c = stats['concurrency']
        technical = scan_has_technical_failure(stats)
        passing = stats['latency_slo_pass'] and not stats['failures']
        status = 'technical review' if technical else ('SLO pass' if passing else 'SLO/admission fail')
        title = esc(f"C{c}: X={stats['p90_interactivity_tokens_s_user']:.2f}, total TPGS={stats['total_tpgs']:.2f}; {status}")
        parts.append(f'<g data-concurrency="{c}" data-status="{status}"><title>{title}</title>')
        if technical:
            parts.append(f'<rect x="{x-5:.2f}" y="{y-5:.2f}" width="10" height="10" fill="#ad6500"/>')
        elif passing:
            parts.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="5" fill="#1769aa"/>')
        else:
            parts.append(f'<path d="M{x-5:.2f},{y-5:.2f}l10,10m0,-10l-10,10" stroke="#bb2839" stroke-width="2.3"/>')
        label = f'C{c}'; label_width = 7 * len(label)
        for dx, dy in [(9, -11), (9, 22), (-label_width-9, -11), (-label_width-9, 22), (9, -29), (9, 40)]:
            lx = min(left+width-label_width, max(left, x+dx))
            ly = min(top+height-2, max(top+13, y+dy))
            box = (lx-2, ly-13, lx+label_width+2, ly+3)
            if not any(box[0] < b[2] and b[0] < box[2] and box[1] < b[3] and b[1] < box[3] for b in labels):
                labels.append(box)
                parts.append(f'<text class="label" x="{lx:.2f}" y="{ly:.2f}">{label}</text>')
                break
        parts.append('</g>')
    parts += ['<text x="105" y="588">Single round per concurrency; lines follow concurrency order. No smoothing or extrapolation.</text>',
              '<text x="105" y="612">SLO: P90 TTFT ≤ 10 s and P90 TPOT ≤ 50 ms; any rejection/error is retained.</text>']
    if missing:
        parts.append('<text x="105" y="636">Not plotted (no successful latency coordinate): ' + ', '.join(f'C{c}' for c in missing) + '</text>')
    parts.append('</svg>')
    return '\n'.join(parts) + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True, help='独立报告consumer产生的final_curve_evidence或含该字段的报告data.json')
    parser.add_argument('--out', type=Path, required=True, help='输出SVG；不覆盖已有文件')
    args = parser.parse_args()
    data = json.loads(args.input.read_text())
    svg = render_svg(data.get('final_curve_evidence', data))
    with args.out.open('x', encoding='utf-8') as stream:
        stream.write(svg)


if __name__ == '__main__':
    main()
