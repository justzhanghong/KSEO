"""搜索阶段范围：新优化合同不执行长输入或最终稳定性验收。"""
import gzip
import json
from pathlib import Path
from .util import KSEOError, file_digest


def validate_optimization_oracles(config):
    """局部正确性请求也属于优化期，部署前核对其完整输入而非正文标签。"""
    for candidate in config.get('candidates', []):
        if not candidate.get('oracle'):
            continue
        path = Path(candidate.get('oracle_contract', ''))
        if not path.is_file() or file_digest(path) != candidate.get('oracle_contract_sha256'):
            raise KSEOError('优化oracle合同必须独立冻结且摘要匹配')
        contract = json.loads(path.read_text())
        dataset = Path(contract['dataset'])
        if file_digest(dataset) != contract.get('dataset_sha256'):
            raise KSEOError('优化oracle负载摘要不符')
        identifiers = set()
        with gzip.open(dataset, 'rt') as stream:
            for line in stream:
                row = json.loads(line)
                prompt = row.get('payload', {}).get('prompt')
                key = row.get('request_id')
                if (not isinstance(prompt, list) or not 0 < len(prompt) <= 100000
                        or any(type(t) is not int or t < 0 for t in prompt)):
                    raise KSEOError('优化oracle实际完整输入必须为1..100000个token ID')
                if not isinstance(key, str) or not key or key in identifiers:
                    raise KSEOError('优化oracle请求ID必须非空且唯一')
                identifiers.add(key)
        if (not identifiers or contract.get('samples') != len(identifiers)
                or contract.get('cold_warm_responses') != 2 * len(identifiers)):
            raise KSEOError('优化oracle样本数及冷暖响应数须与冻结负载一致')
        from .serving_cache_probe import validate_response_counts
        try:validate_response_counts(contract,len(identifiers))
        except ValueError as exc:raise KSEOError(str(exc)) from None


def validate_api_input_scope(acceptance,expected_scope):
    """部署前验证优化API完整ID文件；原生context_length不在此处缩小。"""
    from .serving_cache_probe import cache_engine_count
    cache_engine_count(acceptance)
    if acceptance.get('input_scope','full')!=expected_scope:raise KSEOError('API输入范围与执行阶段不符')
    if expected_scope=='full':return
    if expected_scope!='optimization' or acceptance.get('max_generation_input_tokens')!=100000:raise KSEOError('优化API上限必须明确冻结100000')
    prefix=acceptance.get('load_probe_prefix_ids')
    if not isinstance(prefix,list) or not prefix or any(type(t) is not int or t<0 for t in prefix):raise KSEOError('优化API需要独立普通token ID前缀')
    for name in ('short','long'):
        try:
            path=Path(acceptance[name+'_payload_file'])
            if file_digest(path)!=acceptance.get(name+'_payload_sha256'):raise ValueError('payload digest')
            with gzip.open(path,'rt') as stream:prompt=json.loads(next(stream))['payload']['prompt']
            if (not isinstance(prompt,list) or not prompt or any(type(t) is not int or t<0 for t in prompt)
                    or not 0<len(prefix)+len(prompt)<=min(100000,acceptance['context_length']-2)
                    or prefix[0]==prompt[0]):raise ValueError('actual IDs')
        except (OSError,ValueError,KeyError,TypeError,StopIteration) as exc:
            raise KSEOError('优化API完整输入或冻结摘要无效: '+name) from exc


def validate_optimization_api_inputs(config):
    for candidate in config.get('candidates',[]):
        try:
            profile_path=Path(candidate['platform_config'])
            if file_digest(profile_path)!=candidate['platform_sha256']:raise ValueError('profile digest')
            profile=json.loads(profile_path.read_text())
            acceptance=json.loads(Path(profile['api_acceptance_config']).read_text())
        except (OSError,ValueError,KeyError,TypeError) as exc:
            raise KSEOError('优化候选必须冻结API输入配置') from exc
        validate_api_input_scope(acceptance,'optimization')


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
    validate_optimization_oracles(config)
    validate_optimization_api_inputs(config)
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
