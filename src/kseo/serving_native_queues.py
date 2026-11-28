"""Validate every frozen native engine queue series, without aggregation loss."""
import json
import math
import re

_LABEL = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)=("(?:\\.|[^"\\])*")')
_SAMPLE = re.compile(r'^(vllm:num_requests_(?:running|waiting))\{([^}]*)\}\s+(\S+)\s*$')


def queues(text, engines, model):
    assert isinstance(engines, (list, tuple)) and engines, 'Freeze at least one native engine'
    assert len(set(map(str, engines))) == len(engines), 'Duplicate configured native engine'
    assert all(str(engine) for engine in engines) and isinstance(model, str) and model
    result = {}
    for line in text.splitlines():
        family = line.split('{', 1)[0].split()
        if not family or family[0] not in ('vllm:num_requests_running', 'vllm:num_requests_waiting'):
            continue
        sample = _SAMPLE.fullmatch(line)
        assert sample is not None, 'Malformed native queue sample'
        metric, labels, value = sample.groups()
        parsed = {}
        remainder = labels
        while remainder:
            item = _LABEL.match(remainder)
            assert item is not None and item.group(1) not in parsed, 'Malformed or duplicate label'
            parsed[item.group(1)] = json.loads(item.group(2))
            remainder = remainder[item.end():]
            if remainder:
                assert remainder.startswith(',')
                remainder = remainder[1:]
                assert remainder
        assert set(parsed) == {'engine', 'model_name'} and parsed['model_name'] == model
        key = (metric, parsed['engine'])
        assert key not in result, 'Duplicate native queue series'
        number = float(value)
        assert math.isfinite(number) and number >= 0 and number.is_integer()
        result[key] = number
    expected = {(metric, str(engine)) for engine in engines for metric in
                ('vllm:num_requests_running', 'vllm:num_requests_waiting')}
    assert set(result) == expected, 'Missing, foreign or duplicate engine queue series'
    return result


def idle(text, engines, model):
    return all(value == 0 for value in queues(text, engines, model).values())
