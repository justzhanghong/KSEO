"""到达时间/会话顺序/固定负载窗口调度组件；不提供独立业务验收结论。"""
from collections import defaultdict,deque
from concurrent.futures import ThreadPoolExecutor
import heapq
import math
import threading
import time
import uuid


class SessionPlan:
    """只持有小型metadata，实际payload由当前worker从索引按需取。"""
    def __init__(self,plan,duration):
        self.rows={};self.queues=defaultdict(deque);self.ready=[];self.active={};self.attempted=set();self.finished=set()
        previous=-1
        for ordinal,row in enumerate(plan):
            if row.get('ordinal')!=ordinal or not isinstance(row.get('request_id'),str) or not row['request_id']:raise ValueError('计划须完整、顺序ordinal及非空请求ID')
            if not isinstance(row.get('session'),str) or not row['session']:raise ValueError('计划缺会话')
            offset=row['scheduled_seconds']
            if type(offset) not in (int,float) or not math.isfinite(offset) or not 0<=offset<duration or offset<previous:raise ValueError('计划到达时间非单调或超出负载窗口')
            previous=offset;self.rows[ordinal]=row;self.queues[row['session']].append(ordinal)
        if not plan or len({r['request_id'] for r in plan})!=len(plan):raise ValueError('计划为空或请求ID重复')
        for session,queue in self.queues.items():
            n=queue[0];heapq.heappush(self.ready,(self.rows[n]['scheduled_seconds'],n,session))

    def take(self,now):
        if not self.ready or self.ready[0][0]>now:return None
        _,ordinal,session=heapq.heappop(self.ready)
        if session in self.active or self.queues[session][0]!=ordinal:raise RuntimeError('内部会话调度状态冲突')
        self.queues[session].popleft();self.active[session]=ordinal
        return self.rows[ordinal]

    def release(self,row):
        session=row['session'];ordinal=row['ordinal']
        if self.active.pop(session)!=ordinal:raise RuntimeError('释放不属于该会话当前请求')
        if self.queues[session]:
            n=self.queues[session][0];heapq.heappush(self.ready,(self.rows[n]['scheduled_seconds'],n,session))


def run(plan,*,concurrency,duration_seconds,load_payload,post,emit_event,emit_result,allow_early_completion=False):
    """调用方先验证完整数据/父部署/资源合同；本组件本身不发通过收据。

    post只调用一轮。emit_event写意图、尝试、终态；超时窗口后的未发送计划
    会完整列出。持久化或未知本地错误停止新尝试，已在途请求自然排空。
    """
    if type(concurrency) is not int or concurrency<1:raise ValueError('并发必须为正整数')
    if type(duration_seconds) not in (int,float) or not math.isfinite(duration_seconds) or duration_seconds<=0:raise ValueError('窗口必须为正数')
    schedule=SessionPlan(plan,duration_seconds);condition=threading.Condition();start=threading.Event();stop=threading.Event()
    run_id=uuid.uuid4().hex;origin=None;deadline=None;errors=[];attempts={};terminal={};intents={}
    def fail(error):
        with condition:
            errors.append(dict(type=type(error).__name__,message=str(error)));stop.set();condition.notify_all()
    def event(kind,row,**extra):
        record=dict(kind=kind,ordinal=row['ordinal'],source_request_id=row['request_id'],source_session=row['session'],scheduled_seconds=row['scheduled_seconds'],monotonic=time.perf_counter(),origin_monotonic=origin,deadline_monotonic=deadline,**extra)
        emit_event(record);return record
    def worker():
        start.wait()
        while not stop.is_set():
            row=None
            with condition:
                while row is None and not stop.is_set():
                    now=time.perf_counter()
                    if now>=deadline:return
                    if allow_early_completion and len(schedule.finished)==len(plan):return
                    row=schedule.take(now-origin)
                    if row is None:
                        due=origin+schedule.ready[0][0] if schedule.ready else deadline
                        condition.wait(timeout=max(.0001,min(deadline-now,max(.0001,due-now))))
                if stop.is_set():return
            attempted=False
            try:
                # This read/decompression is outside the global dispatch lock.
                payload=load_payload(row)
                transport='replay-'+run_id+'-'+row['request_id']
                with condition:
                    intent=event('dispatch_intent',row,transport_request_id=transport)
                    intents[row['ordinal']]=intent
                    if time.perf_counter()>=deadline or stop.is_set():
                        event('intent_aborted_before_attempt',row,reason='window_ended' if not stop.is_set() else 'local_failure')
                        return
                    attempt=event('http_attempt',row,transport_request_id=transport)
                    # Logging can block: do not invoke a new client operation if
                    # the deadline has passed while writing its attempt intent.
                    if time.perf_counter()>=deadline:
                        event('attempt_aborted_before_client_call',row,reason='window_ended')
                        return
                    schedule.attempted.add(row['ordinal']);attempts[row['ordinal']]=attempt;attempted=True
                response=post(payload,transport,deadline)
                if response.get('dispatch_not_started') is True:
                    with condition:
                        schedule.attempted.remove(row['ordinal']);attempts.pop(row['ordinal']);attempted=False
                        event('http_not_dispatched',row,reason='deadline_before_http',raw_not_sent=response.get('raw_not_sent'))
                    return
                record=dict(ordinal=row['ordinal'],source_request_id=row['request_id'],source_session=row['session'],transport_request_id=transport,response=response)
                emit_result(record)
                with condition:
                    terminal[row['ordinal']]={key:record[key] for key in ('ordinal','source_request_id','source_session','transport_request_id')};schedule.finished.add(row['ordinal'])
                    event('http_terminal',row,transport_request_id=transport)
            except BaseException as error:
                fail(error)
                if attempted:
                    # If persistence itself failed, this entry remains only in
                    # memory/result and cannot be credited as complete evidence.
                    with condition:terminal.setdefault(row['ordinal'],dict(ordinal=row['ordinal'],local_error=type(error).__name__))
            finally:
                with condition:
                    schedule.release(row);condition.notify_all()
    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        futures=[executor.submit(worker) for _ in range(concurrency)]
        origin=time.perf_counter();deadline=origin+duration_seconds;wall=time.time();start.set()
        with condition:
            while not stop.is_set() and time.perf_counter()<deadline:
                if allow_early_completion and len(schedule.finished)==len(plan):
                    break
                condition.wait(timeout=max(.0001,deadline-time.perf_counter()))
            window_end=time.perf_counter();condition.notify_all()
        for future in futures:
            try:future.result()
            except BaseException as error:fail(error)
    drained=time.perf_counter()
    reason = None
    if not errors:
        if window_end >= deadline:
            reason = 'deadline_reached'
        elif allow_early_completion and len(schedule.finished) == len(plan):
            reason = 'all_requests_completed'
    unsent=[dict(ordinal=n,source_request_id=row['request_id'],source_session=row['session'],scheduled_seconds=row['scheduled_seconds'],reason='local_failure' if errors else 'window_ended',dispatch_intent_exists=n in intents) for n,row in schedule.rows.items() if n not in schedule.attempted]
    return dict(schema='replay_schedule_execution_v1',run_id=run_id,origin_monotonic=origin,started_wall=wall,deadline_monotonic=deadline,observed_window_end_monotonic=window_end,drained_monotonic=drained,
        duration_seconds=duration_seconds,configured_max_concurrency=concurrency,planned=len(plan),attempted=len(attempts),terminal=len(terminal),unsent=unsent,errors=errors,
        load_window_completed=reason=='deadline_reached',completion_reason=reason,coverage_complete=len(attempts)==len(plan),
        complete_evidence=not errors and len(terminal)==len(attempts),retries=0,independent_business_audit='required_not_provided_by_scheduler')
