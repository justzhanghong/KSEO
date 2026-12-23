#!/usr/bin/env python3
"""Add aggregated diagnostic counters to the exact installed scheduler source.

No scheduler decisions change. Each ten-second log reports observations of the
actual branch taken and aggregate per-step budgets, without request contents.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path


def patch(source):
    def replace(old, new):
        nonlocal source
        if source.count(old) != 1:
            raise ValueError(f"Scheduler source diverged at {old[:96]!r}")
        source = source.replace(old, new, 1)

    replace("import time\n", "import time\nfrom collections import Counter as KseoDiagnosticCounter\n")
    replace("from collections import Counter as KseoDiagnosticCounter\n",
            "from collections import Counter as KseoDiagnosticCounter\n"
            "from vllm.v1.core.sched.kseo_mfu_shapes import add_batch as kseo_mfu_add_batch\n")
    replace(
        "        token_budget = self.max_num_scheduled_tokens\n",
        "        kseo_diagnostic = KseoDiagnosticCounter(steps=1)\n"
        "        kseo_diag_begin = time.monotonic()\n"
        "        token_budget = self.max_num_scheduled_tokens\n",
    )
    replace(
        "                if not request_queue or (\n"
        "                    not loads_only and input_budget <= draft_slots\n"
        "                ):\n                    break\n",
        "                if not request_queue or (\n"
        "                    not loads_only and input_budget <= draft_slots\n"
        "                ):\n"
        "                    if request_queue and not loads_only and input_budget <= draft_slots:\n"
        "                        kseo_diagnostic['waiting_input_budget'] += 1\n"
        "                    break\n",
    )
    replace(
        "                loads_only = (\n"
        "                    num_running >= self.max_num_active_reqs or token_budget <= 0\n"
        "                )\n",
        "                loads_only = (\n"
        "                    num_running >= self.max_num_active_reqs or token_budget <= 0\n"
        "                )\n"
        "                if (num_running >= self.max_num_active_reqs\n"
        "                    and (self.waiting or self.kv_holding_waiting or self.async_kv_waiting)):\n"
        "                    kseo_diagnostic['waiting_active_slots'] = 1\n",
    )
    replace(
        "                if (load_kv_async and not self._admits_inflight_kv_load()) or (\n"
        "                    loads_only and not load_kv_async\n"
        "                ):\n",
        "                if (load_kv_async and not self._admits_inflight_kv_load()) or (\n"
        "                    loads_only and not load_kv_async\n"
        "                ):\n"
        "                    if load_kv_async:\n"
        "                        kseo_diagnostic['waiting_inflight_kv_cap'] += 1\n"
        "                        if request_queue is self.async_kv_waiting:\n"
        "                            kseo_diagnostic['waiting_inflight_kv_cap_async_queue'] += 1\n"
        "                        elif request_queue is self.waiting:\n"
        "                            kseo_diagnostic['waiting_inflight_kv_cap_normal_queue'] += 1\n"
        "                        else:\n"
        "                            kseo_diagnostic['waiting_inflight_kv_cap_holding_queue'] += 1\n"
        "                    else:\n"
        "                        kseo_diagnostic['waiting_async_path_needs_running_slot'] += 1\n",
    )
    replace(
        "                if not ready_to_schedule:\n                    skip_request(request_queue)\n",
        "                if not ready_to_schedule:\n"
        "                    kseo_diagnostic['blocked_' + request.status.name] += 1\n"
        "                    skip_request(request_queue)\n",
    )
    replace(
        "                        if ext_tokens is None:\n                            # The request cannot be scheduled because\n",
        "                        if ext_tokens is None:\n"
        "                            kseo_diagnostic['external_lookup_pending'] += 1\n"
        "                            # The request cannot be scheduled because\n",
    )
    replace(
        "                if new_blocks is None:\n                    # The request cannot be scheduled.\n",
        "                if new_blocks is None:\n"
        "                    kseo_diagnostic['waiting_kv_allocate_failed'] += 1\n"
        "                    # The request cannot be scheduled.\n",
    )
    replace(
        "                elif defer_prefills and num_computed_tokens < request.num_tokens - 1:\n",
        "                elif defer_prefills and num_computed_tokens < request.num_tokens - 1:\n"
        "                    kseo_diagnostic['prefill_cadence_deferred'] += 1\n",
    )
    replace(
        "                    self._set_kv_fetch_stage(request, KV_FETCH_IN_PROGRESS)\n                    skip_request(request_queue)\n",
        "                    self._set_kv_fetch_stage(request, KV_FETCH_IN_PROGRESS)\n"
        "                    kseo_diagnostic['kv_load_admitted'] += 1\n"
        "                    if request_queue is self.async_kv_waiting:\n"
        "                        kseo_diagnostic['kv_load_admitted_async_queue'] += 1\n"
        "                    elif request_queue is self.waiting:\n"
        "                        kseo_diagnostic['kv_load_admitted_normal_queue'] += 1\n"
        "                    else:\n"
        "                        kseo_diagnostic['kv_load_admitted_holding_queue'] += 1\n"
        "                    if num_running >= self.max_num_active_reqs:\n"
        "                        kseo_diagnostic['kv_load_admitted_while_slots_full'] += 1\n"
        "                    skip_request(request_queue)\n",
    )
    replace(
        "        # Check if the scheduling constraints are satisfied.\n        total_num_scheduled_tokens = sum(num_scheduled_tokens.values())\n",
        "        # KSEO_SCHED_DIAG: aggregated observational accounting only.\n"
        "        if self.waiting or self.kv_holding_waiting or self.async_kv_waiting:\n"
        "            kseo_diagnostic['steps_waiting'] += 1\n"
        "            if token_budget <= 0:\n"
        "                kseo_diagnostic['waiting_token_budget'] += 1\n"
        "            if input_budget <= draft_slots:\n"
        "                kseo_diagnostic['steps_waiting_input_budget'] += 1\n"
        "        kseo_diagnostic['remaining_token_budget_sum'] += token_budget\n"
        "        kseo_diagnostic['remaining_input_budget_sum'] += input_budget\n"
        "        kseo_diagnostic['running_sum'] += len(self.running)\n"
        "        kseo_diagnostic['admitted_sum'] += len(scheduled_new_reqs)\n"
        "        kseo_diagnostic['scheduled_requests_sum'] += len(num_scheduled_tokens)\n"
        "        kseo_diagnostic['scheduled_tokens_sum'] += sum(num_scheduled_tokens.values())\n"
        "        kseo_diag_now = time.monotonic()\n"
        "        kseo_diagnostic['scheduler_ms_sum'] += (kseo_diag_now - kseo_diag_begin) * 1000\n"
        "        if not hasattr(self, '_kseo_diag_totals'):\n"
        "            self._kseo_diag_totals = KseoDiagnosticCounter()\n"
        "            self._kseo_diag_last = kseo_diag_now\n"
        "        self._kseo_diag_totals.update(kseo_diagnostic)\n"
        "        if kseo_diag_now - self._kseo_diag_last >= 10.0:\n"
        "            logger.info('KSEO_SCHED_DIAG elapsed_s=%.3f %s',\n"
        "                        kseo_diag_now - self._kseo_diag_last, dict(self._kseo_diag_totals))\n"
        "            self._kseo_diag_totals.clear()\n"
        "            self._kseo_diag_last = kseo_diag_now\n"
        "        # Check if the scheduling constraints are satisfied.\n"
        "        total_num_scheduled_tokens = sum(num_scheduled_tokens.values())\n",
    )
    replace(
        '        with record_function_or_nullcontext("schedule: update_after_schedule"):\n',
        '        kseo_mfu_add_batch(self, scheduler_output, logger)\n'
        '        with record_function_or_nullcontext("schedule: update_after_schedule"):\n',
    )
    compile(source, "scheduler.py", "exec")
    return source


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    original = args.source.read_bytes()
    result = patch(original.decode()).encode()
    args.destination.write_bytes(result)
    receipt = {"original_sha256": sha256(original).hexdigest(),
               "patched_sha256": sha256(result).hexdigest(),
               "compile_ok": True, "observation_only": True}
    args.destination.with_name("manifest.json").write_text(json.dumps(receipt, indent=2)+"\n")
    print(json.dumps(receipt))


if __name__ == "__main__":
    main()
