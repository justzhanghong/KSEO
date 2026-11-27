"""Predeclared functional-cache probe topology; never used for speed prewarming."""

def cache_engine_count(config):
    value=config.get('cache_engine_count',1)
    if type(value) is not int or not 1<=value<=64:
        raise ValueError('cache_engine_count必须在测试前冻结为1..64的实际缓存引擎数')
    return value


def cache_phases(config):
    count=cache_engine_count(config)
    return ('cold',*(f'warm-prime-{i}' for i in range(1,count)),'warm')


def validate_response_counts(contract,samples):
    count=cache_engine_count(contract)
    if contract.get('cold_warm_responses')!=2*samples:
        raise ValueError('原冷暖响应数量必须保留2倍样本数')
    if count>1 and (contract.get('priming_responses')!=samples*(count-1)
                    or contract.get('total_responses')!=samples*(count+1)):
        raise ValueError('多引擎填充及总响应数量必须预先明确冻结')
