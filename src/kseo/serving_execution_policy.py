"""搜索阶段范围：新优化合同不执行长输入或最终稳定性验收。"""
import gzip
import json
from pathlib import Path
from .util import KSEOError, file_digest


def validate_representatives(config, cases, dataset_root):
    phase = config.get('execution_phase', 'legacy_full')
    if phase not in ('legacy_full', 'optimization'):
        raise KSEOError('未知搜索执行阶段')
    if not cases or any(c.get('capability') != 'SUPPORTED' for c in cases):
        raise KSEOError('代表场景必须合法且非空')
    if phase == 'legacy_full':
        if not {65536, 131072} <= {c['body_tokens'] for c in cases}:
            raise KSEOError('历史合同代表场景必须包含64K和128K')
        return
    if config.get('max_input_tokens') != 100000:
        raise KSEOError('优化阶段实际输入上限必须冻结为100000')
    if config['final_selection']['case_id'] not in {c['id'] for c in cases}:
        raise KSEOError('优化阶段选择规则须指向本阶段已测场景')
    for case in cases:
        path = Path(dataset_root) / case['file']
        if file_digest(path) != case['sha256']:
            raise KSEOError('优化负载摘要不符')
        count = 0
        with gzip.open(path, 'rt') as stream:
            for line in stream:
                row = json.loads(line)
                actual = row.get('input_tokens')
                prompt = row.get('payload', {}).get('prompt')
                # 该搜索入口只接受已tokenize的完整输入ID，避免正文长度替代实际长度。
                if (type(actual) is not int or not 0 < actual <= 100000
                        or not isinstance(prompt, list) or len(prompt) != actual
                        or any(type(t) is not int or t < 0 for t in prompt)):
                    raise KSEOError('优化case实际完整输入必须为1..100000个token ID')
                count += 1
        if count != case['requests']:
            raise KSEOError('优化case请求数不符')
