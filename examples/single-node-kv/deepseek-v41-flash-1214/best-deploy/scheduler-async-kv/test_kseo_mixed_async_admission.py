"""Exercise the installed Scheduler with remote and local async KV hits.

The connector fixture returns the same match outcomes as the NIXL and
MooncakeStore scheduler-side interfaces. It deliberately does not execute
their transport or GPU kernels.
"""

import pytest

from vllm.distributed.kv_transfer.kv_connector.v1.mooncake.store.connector import (
    MooncakeStoreConnector,
)
from vllm.distributed.kv_transfer.kv_connector.v1.multi_connector import MultiConnector
from vllm.distributed.kv_transfer.kv_connector.v1.nixl import NixlConnector
from vllm.engine.arg_utils import EngineArgs
from vllm.utils.argparse_utils import FlexibleArgumentParser
from vllm.v1.request import RequestStatus

from .utils import (
    create_model_runner_output,
    create_request,
    create_scheduler,
    create_vllm_config,
)


def test_async_admission_cli_and_multi_connector_classifier():
    parser = EngineArgs.add_cli_args(FlexibleArgumentParser())
    model = ["--model", "facebook/opt-125m", "--tokenizer", "facebook/opt-125m"]
    assert EngineArgs.from_cli_args(parser.parse_args(model)).max_num_inflight_kv_loads is None
    args = EngineArgs.from_cli_args(parser.parse_args(model + ["--max-num-inflight-kv-loads", "24"]))
    assert args.max_num_inflight_kv_loads == 24

    # may_load_async is a pure capability query and does not need an RDMA store
    # or NIXL worker. Use the actual connector methods with dummy requests.
    connector = object.__new__(MultiConnector)
    connector._connectors = (object.__new__(NixlConnector), object.__new__(MooncakeStoreConnector))
    assert connector.may_load_async(create_request(do_remote_prefill=True))
    assert not connector.may_load_async(create_request())


@pytest.mark.parametrize("cap", [None, 1])
def test_remote_and_local_async_hits_share_admission_cap(monkeypatch, cap):
    config = create_vllm_config(
        max_num_seqs=2,
        kv_connector="MockKVConnector",
        kv_connector_extra_config={"matched_tokens": 0, "is_async": False},
    )
    config.scheduler_config.max_num_inflight_kv_loads = cap
    scheduler = create_scheduler(config)
    block = config.cache_config.block_size

    remote = create_request(block_size=block, num_tokens=3 * block,
                            do_remote_prefill=True)
    mooncake_hit = create_request(block_size=block, num_tokens=3 * block)
    local_miss = create_request(block_size=block, num_tokens=block)

    def match(request, num_computed_tokens):
        if request in (remote, mooncake_hit):
            return block, True
        return 0, False

    monkeypatch.setattr(scheduler.connector, "get_num_new_matched_tokens", match)
    for request in (remote, mooncake_hit, local_miss):
        scheduler.add_request(request)

    first = scheduler.schedule()
    assert remote.status == RequestStatus.WAITING_FOR_REMOTE_KVS

    if cap is None:
        assert mooncake_hit.status == RequestStatus.WAITING_FOR_REMOTE_KVS
        assert local_miss in scheduler.running
        return

    # The upstream classifier puts Mooncake-like hits without remote-prefill
    # metadata in the ordinary waiting queue. When its head hits the global
    # cap, the scan stops even though this mixed batch still has running slots.
    assert mooncake_hit.status == RequestStatus.WAITING
    assert local_miss.status == RequestStatus.WAITING
    assert not scheduler.running

    scheduler.update_from_output(
        first,
        create_model_runner_output([], finished_recving={remote.request_id}),
    )
    scheduler.schedule()

    assert remote in scheduler.running
    assert mooncake_hit.status == RequestStatus.WAITING_FOR_REMOTE_KVS
    assert local_miss in scheduler.running
