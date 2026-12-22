"""Aggregate logical target-model work from the actual scheduler batch shapes."""
from collections import Counter
from time import monotonic


def prefix_pairs(position, ratio, cap=None):
    """Sum floor(i / ratio), optionally capped, for positions 1..position."""
    if position <= 0:
        return 0
    if cap is not None and position >= ratio * cap:
        boundary = ratio * cap - 1
        return prefix_pairs(boundary, ratio) + (position - boundary) * cap
    quotient, remainder = divmod(position, ratio)
    return ratio * quotient * (quotient - 1) // 2 + quotient * (remainder + 1)


def add_range(totals, label, start, end):
    totals[label + '_tokens'] += end - start
    for key, ratio, cap in (
        ('swa_pairs', 1, 128), ('compressed2_pairs', 2, 512),
        ('compressed1_pairs', 1, 512), ('dense2_pairs', 2, None),
        ('dense1_pairs', 1, None), ('candidate_pairs', 1, 16384),
    ):
        totals[label + '_' + key] += prefix_pairs(end, ratio, cap) - prefix_pairs(start, ratio, cap)


def add_batch(scheduler, output, logger):
    """Use uncached scheduled query positions; no request identifiers are logged."""
    started = monotonic()
    totals = getattr(scheduler, '_kseo_mfu_shapes', None)
    if totals is None:
        totals = scheduler._kseo_mfu_shapes = Counter()
        scheduler._kseo_mfu_since = started
    totals['batches'] += 1
    totals['scheduled_tokens'] += output.total_num_scheduled_tokens
    for req_id, query_len in output.num_scheduled_tokens.items():
        request = scheduler.requests.get(req_id)
        if request is None:
            totals['missing_request_shapes'] += 1
            continue
        start = request.num_computed_tokens
        end = start + query_len
        add_range(totals, 'all', start, end)
        # In bounded eager replay, layers from the final KV source can process
        # only trailing-window queries. Graph batches can retain every row.
        add_range(totals, 'tail', max(start, end - 128), end)
        prompt = max(0, min(query_len, request.num_prompt_tokens - start))
        totals['prefill_tokens'] += prompt
        totals['decode_tokens'] += query_len - prompt
        totals['logit_tokens_estimate'] += query_len - prompt + int(prompt > 0 and end >= request.num_prompt_tokens)
        totals['spec_verification_tokens'] += len(output.scheduled_spec_decode_tokens.get(req_id, ()))
    ended = monotonic()
    totals['observer_ms'] += (ended - started) * 1000
    if ended - scheduler._kseo_mfu_since >= 10.0:
        logger.info('KSEO_MFU_SHAPE elapsed_s=%.3f %s', ended - scheduler._kseo_mfu_since, dict(totals))
        totals.clear()
        scheduler._kseo_mfu_since = ended


def add_model_batch(state, batch, logger):
    """Read actual decoder replay row selection from the model runner on TP rank 0."""
    if getattr(state, '_kseo_mfu_model_disabled', False) or batch.num_reqs <= 0:
        return
    started = monotonic()
    try:
        import numpy as np

        def sums(position, ratio, cap):
            limited = np.minimum(position, ratio*cap-1) if cap is not None else position
            quotient, remainder = np.divmod(limited, ratio)
            result = ratio*quotient*(quotient-1)//2 + quotient*(remainder+1)
            if cap is not None:
                result += (position-limited)*cap
            return result

        n = batch.num_reqs
        queries = np.diff(batch.query_start_loc_np[:n+1]).astype(np.int64)
        ends = batch.seq_lens_cpu_upper_bound[:n].numpy().astype(np.int64)
        if np.any(queries < 0) or np.any(ends < queries):
            return
        layers = state.decoder_replay_layers
        replay = layers.replay_batch if layers is not None else None
        kept = queries
        if replay is not None:
            kept = np.where(state._keeps_rows_np[batch.idx_mapping_np[:n]], queries,
                            np.minimum(queries, layers.window))
            if int(kept.sum()) != replay.rows.numel():
                return
        totals = getattr(state, '_kseo_mfu_model_totals', None)
        if totals is None:
            totals = state._kseo_mfu_model_totals = Counter()
            state._kseo_mfu_model_since = started
        totals['batches'] += 1
        totals['replay_batches'] += int(replay is not None)
        totals['scheduled_tokens'] += int(queries.sum())
        for label, lengths in (('all', queries), ('tail', kept)):
            totals[label+'_tokens'] += int(lengths.sum())
            begin = ends - lengths
            for key, ratio, cap in (
                ('swa_pairs', 1, 128), ('compressed2_pairs', 2, 512),
                ('compressed1_pairs', 1, 512), ('dense2_pairs', 2, None),
                ('dense1_pairs', 1, None), ('candidate_pairs', 1, 16384),
            ):
                totals[label+'_'+key] += int((sums(ends, ratio, cap)-sums(begin, ratio, cap)).sum())
        prefilling = batch.is_prefilling_np[:n]
        totals['logit_tokens_estimate'] += int(queries[~prefilling].sum() + prefilling.sum())
        ended = monotonic()
        totals['observer_ms'] += (ended-started)*1000
        if ended-state._kseo_mfu_model_since >= 10.0:
            logger.info('KSEO_MFU_MODEL elapsed_s=%.3f %s', ended-state._kseo_mfu_model_since, dict(totals))
            totals.clear()
            state._kseo_mfu_model_since = ended
    except (AttributeError, IndexError, RuntimeError, TypeError, ValueError) as error:
        state._kseo_mfu_model_disabled = True
        logger.warning('KSEO_MFU_MODEL_OBSERVE_FAILED %s', error)
