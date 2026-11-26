"""可选适配器的CPU契约测试；使用内存fixture，不访问真实pool或GPU。"""
import ctypes,importlib.util,json,select,tempfile,time,unittest
from pathlib import Path

source=Path(__file__).parents[1]/'examples/adapters/mooncake_queue_client.py'
spec=importlib.util.spec_from_file_location('mooncake_queue_client',source)
client=importlib.util.module_from_spec(spec);spec.loader.exec_module(client)

class MemoryFixture:
 def __init__(self,data):self.data=data;self.lookup_error=False;self.short_read=False
 def batch_is_exist(self,keys):return [-1 if self.lookup_error else int(key in self.data) for key in keys]
 def batch_put_from(self,keys,ptrs,sizes):
  for key,ptr,size in zip(keys,ptrs,sizes):self.data[key]=ctypes.string_at(ptr,size)
  return [0]*len(keys)
 def batch_get_into(self,keys,ptrs,sizes):
  result=[]
  for key,ptr,size in zip(keys,ptrs,sizes):
   data=self.data.get(key,b'');n=min(len(data),size)-(1 if self.short_read else 0);n=max(n,0);ctypes.memmove(ptr,data,n);result.append(n if data else -1)
  return result
 def close(self):return 0

class QueueClientTests(unittest.TestCase):
 def completion(self,obj):
  self.assertTrue(select.select([obj.event_fd()],[],[],3)[0]);rows=obj.drain_completions();self.assertEqual(len(rows),1);self.assertEqual(obj.drain_completions(),[]);return rows[0]
 def test_cross_client_pointer_roundtrip_and_missing_bitmap(self):
  with tempfile.TemporaryDirectory() as tmp:
   shared={};a=client.MooncakeQueueClient(MemoryFixture(shared),Path(tmp)/'a.jsonl');b=client.MooncakeQueueClient(MemoryFixture(shared),Path(tmp)/'b.jsonl')
   try:
    value=bytearray(b'opaque-gdn-and-kv-state');a.submit_batch_set(['key'],[memoryview(value)]);self.assertTrue(self.completion(a)[1]);self.assertEqual(shared['key'],value)
    b.submit_batch_exists(['key','missing']);self.assertEqual(self.completion(b)[3],[True,False])
    target=bytearray(len(value));b.submit_batch_get(['key'],[memoryview(target)]);self.assertEqual(self.completion(b)[3],[True]);self.assertEqual(target,value)
    self.assertEqual(a.audit_status()['issued_tasks'],1);self.assertEqual(a.audit_status()['written_records'],1)
    self.assertEqual(b.audit_status()['issued_tasks'],2);self.assertEqual(b.audit_status()['written_records'],2)
    stored=json.loads((Path(tmp)/'a.jsonl').read_text());loaded=json.loads((Path(tmp)/'b.jsonl').read_text().splitlines()[-1])
    for row in (stored,loaded):
     self.assertEqual(row['key_bytes_acknowledged'],[len(value)]);self.assertEqual(row['buffer_sizes'],[len(value)]);self.assertEqual(row['bytes_acknowledged'],len(value))
   finally:a.close();b.close()
 def test_lookup_error_is_visible_and_short_read_is_not_success(self):
  with tempfile.TemporaryDirectory() as tmp:
   fixture=MemoryFixture({'key':b'1234'});obj=client.MooncakeQueueClient(fixture,Path(tmp)/'trace.jsonl')
   try:
    fixture.lookup_error=True;obj.submit_batch_exists(['key']);row=self.completion(obj);self.assertFalse(row[1]);self.assertTrue(row[2])
    fixture.lookup_error=False;fixture.short_read=True;obj.submit_batch_get(['key'],[memoryview(bytearray(4))]);row=self.completion(obj);self.assertFalse(row[1]);self.assertEqual(row[3],[False])
   finally:obj.close()
 def test_duplicate_store_does_not_overwrite_shared_immutable_object(self):
  with tempfile.TemporaryDirectory() as tmp:
   data={'key':b'original'};obj=client.MooncakeQueueClient(MemoryFixture(data),Path(tmp)/'trace.jsonl')
   try:
    obj.submit_batch_set(['key'],[memoryview(bytearray(b'changed!'))]);self.assertTrue(self.completion(obj)[1]);self.assertEqual(data['key'],b'original')
    row=json.loads((Path(tmp)/'trace.jsonl').read_text());self.assertEqual(row['key_bytes_acknowledged'],[0]);self.assertEqual(row['native_key_indices'],[]);self.assertEqual(row['bytes_acknowledged'],0)
   finally:obj.close()

if __name__=='__main__':unittest.main()
