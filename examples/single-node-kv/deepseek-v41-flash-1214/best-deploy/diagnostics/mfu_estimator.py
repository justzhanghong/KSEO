"""Precision-reference MFU estimates for the pinned DeepSeek V4.1 text model.

Count logical multiply-adds (two FLOPs), excluding draft-only network,
padding, replicated work, attention softmax and elementwise kernels. The
two replay estimates use the same recorded query shapes. They differ in
whether the latter layers retain all rows or only the trailing SWA window.
"""
from datetime import timedelta
from statistics import mean


# NVIDIA HGX B300 dense FP8 is 72 PF/s sparse / 2 / 8 GPUs.
FP8_DENSE_PEAK = 4.5e15
FP4_DENSE_PEAK = 13.5e15


def ffn_flops_per_token(config):
    return 6 * config['hidden_size'] * config['moe_intermediate_size'] * (
        config['num_experts_per_tok'] + config['n_shared_experts'])


def logical_flops(config, shape, trim):
    h = config['hidden_size']
    heads, dim = config['num_attention_heads'], config['head_dim']
    q, o, groups = config['q_lora_rank'], config['o_lora_rank'], config['o_groups']
    ih, idim = config['index_n_heads'], config['index_head_dim']
    cut = max(config['kv_source_layer_ids'])
    hc = config['hc_mult']
    ffn = ffn_flops_per_token(config)
    router = 2 * h * config['n_routed_experts']
    projections = 2 * (h * (q + dim) + q * heads * dim + heads * dim * o + groups * o * h)
    mhc = 4 * hc * h * (2 + hc) * hc
    total = 0
    # DeepSeek-V4.1 appends DSpark draft entries to compress_ratios.
    # This reference counts only the declared target layers, whose expert
    # and attention dimensions are the target-model dimensions above.
    ratios = config['compress_ratios']
    target_layers = config.get('num_hidden_layers', len(ratios))
    if type(target_layers) is not int or not 0 < target_layers <= len(ratios):
        raise ValueError('Invalid target layer count for compress_ratios')
    for layer, ratio in enumerate(ratios[:target_layers]):
        label = 'tail' if trim and layer >= cut else 'all'
        n = shape.get(label + '_tokens', 0)
        total += n * (ffn + router + projections + mhc)
        pairs = shape.get(label + '_swa_pairs', 0)
        if ratio:
            pairs += shape.get(f'{label}_compressed{ratio}_pairs', 0)
        total += 4 * heads * dim * pairs
        if layer in config['index_source_layer_ids']:
            total += 2 * n * (q * ih * idim + h * ih)
            index_key = ('candidate_pairs' if layer > config['candidate_source_layer_id']
                         else f'dense{ratio}_pairs')
            total += 2 * ih * idim * shape.get(label + '_' + index_key, 0)
        if layer in config['kv_source_layer_ids']:
            source_tokens = shape.get('all_tokens', 0) if layer == cut else n
            total += 2 * source_tokens * (h * dim * (2 if ratio > 1 else 1) + dim * idim)
        if layer in config['engram_layer_ids']:
            embedding_width = (config['engram_max_ngram_size'] - 1) * config['engram_n_heads'] * config['engram_head_dim']
            total += 2 * n * embedding_width * h * (hc + 1)
    total += 2 * h * config['vocab_size'] * shape.get('logit_tokens_estimate', 0)
    return total


def distribution(values):
    if not values:
        return None
    ordered = sorted(values)
    result = {'samples': len(values), 'mean': mean(values), 'min': ordered[0], 'max': ordered[-1]}
    for q in (50, 90, 95, 99):
        index = (len(values) - 1) * q / 100
        lower = int(index)
        result[f'p{q}'] = ordered[lower] + (index - lower) * (ordered[min(lower + 1, len(values)-1)] - ordered[lower])
    return result


def summarize(config, workers, manifest, formal_start, formal_stop):
    """Align individual 10-second log intervals into complete common 30-second bins."""
    def observation_rows(items):
        rows = []
        for item in items:
            end = item['end']
            seconds = item['seconds']
            start = end - timedelta(seconds=seconds)
            shape = item['shape']
            if seconds <= 0 or shape.get('all_tokens', 0) != shape['scheduled_tokens']:
                continue
            rows.append((start, end, logical_flops(config, shape, True), logical_flops(config, shape, False), shape['scheduled_tokens']))
        return rows

    def rates(rows, start, end):
        lo = hi = tokens = duration = 0.0
        for a,b,f_lo,f_hi,n in rows:
            overlap = max(0.0,(min(b,end)-max(a,start)).total_seconds())
            if overlap > 0:
                fraction = overlap / (b-a).total_seconds()
                lo += fraction * f_lo
                hi += fraction * f_hi
                tokens += fraction * n
                duration += overlap
        # Docker log wall timestamps can drift slightly versus the logger's
        # monotonic elapsed seconds, so tolerate at most one second per bin.
        if duration < 29.0:
            return None
        return lo/duration,hi/duration,tokens/duration

    samples = {}
    model_samples = {}
    for name, worker in workers.items():
        rows = observation_rows(worker.get('mfu_shapes', []))
        if not rows:
            return {'available': False, 'reason': f'Missing valid shape observations for {name}'}
        samples[name] = rows
        model_samples[name] = observation_rows(worker.get('mfu_model', []))
    lower = max(formal_start, *(rows[0][0] for rows in samples.values()))
    upper = min(formal_stop, *(rows[-1][1] for rows in samples.values()))
    bins = []
    t = lower
    while t + timedelta(seconds=30) <= upper:
        end = t + timedelta(seconds=30)
        values = {}
        model_values = {}
        for name, rows in samples.items():
            value = rates(rows,t,end)
            if value is None:
                break
            values[name] = value
            model_value = rates(model_samples[name],t,end)
            if model_value is not None:
                model_values[name] = model_value
        if len(values) == len(samples):
            bins.append({'start': t.isoformat(), 'end': end.isoformat(), 'worker_flop_rates': values,
                         'model_flop_rates':model_values})
        t = end
    if not bins:
        return {'available': False, 'reason': 'No complete aligned 30-second MFU bins'}
    instances = manifest['instances']
    groups = {'all': list(instances)}
    for role in {item['role'] for item in instances.values()}:
        groups[role] = [name for name, item in instances.items() if item['role'] == role]
    groups.update({name: [name] for name in instances})
    result = {}
    for group, names in groups.items():
        n_gpu = sum(len(instances[name]['gpu_ids']) for name in names)
        peak = n_gpu * FP8_DENSE_PEAK
        lower = [sum(row['worker_flop_rates'][name][0] for name in names) / peak * 100 for row in bins]
        upper = [sum(row['worker_flop_rates'][name][1] for name in names) / peak * 100 for row in bins]
        result[group] = {'gpus': n_gpu, 'fp8_reference_trim_pct': distribution(lower),
                         'fp8_reference_all_rows_pct': distribution(upper),
                         'fp4_reference_all_rows_pct': distribution([value / 3 for value in upper])}
        observed = [row for row in bins if all(name in row['model_flop_rates'] for name in names)]
        if observed:
            actual = [sum(row['model_flop_rates'][name][0] for name in names)/peak*100 for row in observed]
            model_tokens = sum(row['model_flop_rates'][name][2] for row in observed for name in names)
            scheduler_tokens = sum(row['worker_flop_rates'][name][2] for row in observed for name in names)
            result[group].update(fp8_reference_observed_replay_pct=distribution(actual),
                                 fp4_reference_observed_replay_pct=distribution([x/3 for x in actual]),
                                 model_shape_coverage_pct=100*model_tokens/scheduler_tokens if scheduler_tokens else None)
    return {'available': True, 'bin_seconds': 30, 'samples': len(bins),
            'basis': 'main target-model major logical matrix FLOPs, observed scheduled tokens and context; FP8 dense reference',
            'peak_fp8_flops_per_gpu': FP8_DENSE_PEAK, 'peak_fp4_flops_per_gpu': FP4_DENSE_PEAK,
            'groups': result, 'bins': bins}
