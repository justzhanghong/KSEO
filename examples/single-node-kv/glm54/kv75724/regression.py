# SPDX-License-Identifier: Apache-2.0
import sys,os
import vllm
import vllm.v1.core as core
import vllm.v1.core.sched as sched
for pkg in (core,sched):
    pkg.__path__.insert(0, '/check/'+sys.argv[1]+'/'+pkg.__name__.replace('vllm.','').replace('.','/'))
from vllm.v1.core.sched.scheduler import Scheduler
from vllm.v1.core.kv_cache_manager import KVCacheManager
from vllm.v1.core.single_type_kv_cache_manager import FullAttentionManager
import inspect
print(inspect.getfile(Scheduler),inspect.getfile(FullAttentionManager),flush=True)
from types import SimpleNamespace as Obj
from unittest.mock import Mock
from vllm.v1.request import RequestStatus
from vllm.v1.core.single_type_kv_cache_manager import SlidingWindowManager
def block(ref=1, pad=False):
    return Obj(ref_cnt=ref,is_null=pad)

# 3 window pages held as 12 null slots + one live page. 2 more real pages needed.
mgr=object.__new__(SlidingWindowManager)
mgr.block_size=16
mgr.sliding_window=48
mgr.max_admission_blocks_per_request=3
mgr.req_to_blocks={'r':[block(0,True)]*12+[block()]}
mgr.num_cached_block={'r':13}
mgr._num_unbacked_leading_blocks=lambda n:0
mgr.get_num_skipped_tokens=lambda n:max(0,n-48)
needed=mgr.get_num_blocks_to_allocate('r',240,[],208,208,240,apply_admission_cap=True)
print('remaining pages',needed,flush=True)
# New request of 5 blocks with a 2-block async hit. Pool of 6, 3 reserved.
k=object.__new__(KVCacheManager)
k.max_model_len=1048576
k.empty_kv_cache_blocks=Obj(blocks=([],))
k.watermark_blocks=0
k.enable_caching=False
k.track_kv_cache_events=False
k.reclaim_blocks=None
k.block_pool=Mock()
k.block_pool.get_num_free_blocks.return_value=6
k.coordinator=Mock()
k.coordinator.get_num_blocks_to_allocate.side_effect=lambda **kw: (kw['num_tokens']+15)//16
k.coordinator.allocate_new_blocks.return_value=([],)
k.create_kv_cache_blocks=lambda *a:True
req=Obj(request_id='r',num_in_flight_tokens=0,num_tokens=80,num_prompt_tokens=80,num_computed_tokens=0,status=RequestStatus.WAITING)
def check(reserve):
    return k.allocate_slots(req,0,num_external_computed_tokens=32,delay_cache_blocks=True,full_sequence_must_fit=True,reserved_blocks=reserve)
denied=check(3) is None
print('overcommit denied',denied,flush=True)
if sys.argv[1]=='original':
    assert needed==0 and not denied
else:
    assert needed==2 and denied
    assert check(1) is not None
    assert mgr.num_recyclable_hit_blocks([block(0,True),block(),block(2)])==1
    assert mgr.num_recyclable_hit_blocks([block(0,True)]*30+[block(2)])==0
    print('exact fit, shared prefix, null padding PASS')

# An anonymized, rounded capacity model. Real allocator, fake free list.
# Three long full-attention prompts with cached prefixes that fit, tails that do not.
import math
k.coordinator.get_num_blocks_to_allocate.side_effect=lambda **kw: math.ceil(kw["num_tokens"]/64)
pool=1406690//64
sizes=[723427,291579,413230]
hits=[n//64-tail for n,tail in zip(sizes,(180,170,400))]
accepted=[]
reserved=0
for length,hit in zip(sizes,hits):
    req.num_tokens=req.num_prompt_tokens=length
    k.block_pool.get_num_free_blocks.return_value=pool
    if k.allocate_slots(req,0,num_external_computed_tokens=hit*64,
                        delay_cache_blocks=True,full_sequence_must_fit=True,
                        reserved_blocks=reserved) is not None:
        pool-=hit
        reserved+=math.ceil(length/64)-hit
        accepted.append(length)
print('admitted',len(accepted),'free',pool,'reserved',reserved)
if sys.argv[1]=='original':
    assert len(accepted)==3 and pool<reserved
else:
    assert len(accepted)==2 and pool>=reserved
