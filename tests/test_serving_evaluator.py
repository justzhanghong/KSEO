"""CPU-only synthetic records verify independent audit and tamper rejection."""
import copy,gzip,hashlib,json,tempfile,unittest
from pathlib import Path
from kseo.serving_evaluator import audit_case,matches_report
from kseo.serving_measure import summarize
class IndependentTests(unittest.TestCase):
    def test_independent_percentiles_payload_identity_and_false_summary(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);payloads=[];rows=[]
            for i in range(10):
                payload=dict(model='synthetic',prompt=[i]*10,max_tokens=256)
                payloads.append(dict(request_id=str(i),input_tokens=10,payload=payload))
                rows.append(dict(request_id=str(i),status='completed',input_tokens=10,expected_input_tokens=10,output_tokens=256,cache_read_tokens=0,start_monotonic=i*3,first_output_monotonic=i*3+1+i*.01,last_output_monotonic=i*3+2,end_monotonic=i*3+2.1,payload_sha256=hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()))
            source=root/'case.jsonl.gz'
            with gzip.open(source,'wt') as stream:
                for row in payloads:stream.write(json.dumps(row)+'\n')
            case=dict(id='synthetic-case',requests=10,shared_prefix_ratio=0,file=source.name,sha256=hashlib.sha256(source.read_bytes()).hexdigest())
            raw=root/'requests.jsonl';raw.write_text(''.join(json.dumps(row)+'\n' for row in rows))
            developer=summarize(rows,case);developer['raw_sha256']=hashlib.sha256(raw.read_bytes()).hexdigest()
            independent=audit_case(root,case,dataset_root=root)
            self.assertTrue(independent['passed']);self.assertTrue(matches_report(independent,developer));self.assertAlmostEqual(independent['ttft_ms']['mean'],1045)
            forged=copy.deepcopy(developer);forged['ttft_ms']['mean']=1;self.assertFalse(matches_report(independent,forged))
            rows[0]['output_tokens']=255;raw.write_text(''.join(json.dumps(row)+'\n' for row in rows));self.assertFalse(audit_case(root,case,dataset_root=root)['passed'])
if __name__=='__main__':unittest.main()
