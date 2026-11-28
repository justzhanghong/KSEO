"""CPU-only delayed-storage qualification; no GPU or model requests."""
from pathlib import Path
import importlib.util,json,threading,time,unittest
P=Path(__file__).resolve().parents[1]/'examples/adapters/serving_observe_buffered.py'
spec=importlib.util.spec_from_file_location('buffered_resource_observer',P)
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class BufferedObserverTests(unittest.TestCase):
    def test_every_row_is_retained_in_order(self):
        stop=threading.Event();seen=[]
        def sample():
            seen.append(len(seen)+1)
            if len(seen)==8:stop.set()
            return dict(sequence=seen[-1])
        rows,error=m.collect_buffered(sample,lambda line:None,stop,interval=.001)
        self.assertIsNone(error);self.assertEqual([json.loads(x)['sequence']for x in rows],list(range(1,9)))
    def test_slow_ready_write_does_not_block_sampling(self):
        stop=threading.Event();seen=[];ready=[]
        def sample():
            seen.append(time.monotonic())
            if len(seen)==25:stop.set()
            return dict(monotonic=seen[-1])
        def delayed(line):time.sleep(.15);ready.append(line)
        rows,error=m.collect_buffered(sample,delayed,stop,interval=.01)
        self.assertIsNone(error);self.assertEqual(len(rows),25);self.assertEqual(ready,rows[:1])
        self.assertLess(max(b-a for a,b in zip(seen,seen[1:])),.08)
    def test_memory_limit_never_returns_success(self):
        rows,error=m.collect_buffered(lambda:dict(data='x'*80),lambda line:None,threading.Event(),interval=.001,max_buffer_bytes=110)
        self.assertIsInstance(error,MemoryError);self.assertEqual(len(rows),1)
    def test_artifact_writer_failure_is_not_success(self):
        def failed(line):raise OSError('synthetic storage failure')
        rows,error=m.collect_buffered(lambda:dict(sequence=1),failed,threading.Event(),interval=.001)
        self.assertIsInstance(error,OSError);self.assertGreaterEqual(len(rows),1)
if __name__=='__main__':unittest.main()
