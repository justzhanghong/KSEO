"""CPU report protocol fixtures only; no PDF rendering or model acceptance credit."""
from pathlib import Path
import copy,hashlib,html,importlib.util,json,tempfile,unittest
ROOT=Path(__file__).resolve().parents[1]
p=ROOT/'examples/adapters/serving_standard_report.py';spec=importlib.util.spec_from_file_location('standard_report_under_test',p);report=importlib.util.module_from_spec(spec);spec.loader.exec_module(report)

class ReportAckTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        headers=[['输入长度','并发','TTFT均值（ms）','TTFT P90（ms）','TPOT均值（ms/token）','TPOT P90（ms/token）','完整耗时均值（s）','完整耗时P90（s）','满足均值SLA'],['输入长度','并发','TTFT P50（ms）','TTFT P99（ms）','TPOT P50（ms/token）','TPOT P99（ms/token）','完整耗时P50（s）','完整耗时P99（s）'],['输入长度','并发','请求数','完成数','固定256数','失败/未完成','实际缓存命中率','整机输出（tok/s）','总处理（tok/s）','每GPU总吞吐（tok/(GPU·s)）']]
        (self.root/'columns.json').write_text(json.dumps(dict(headers=headers),ensure_ascii=False))
        self.point=dict(case_id='standard-i100000-o768-c21',audit_sha256='f'*64,audit=dict(path=str(self.root/'original-audit.json'),sha256='a'*64),identity=dict(deployment_id='synthetic-CPU-only',gpu_uuids=['fake0','fake1']),statistics=dict(sent=3,counts=dict(success=2,other_error=1),cache_hit_ratio_total=.5,statistics=dict(ttft_seconds=dict(mean=.1,p90=.2,p50=.1,p99=.3),tpot_ms=dict(mean=20.,p90=40.,p50=15.,p99=50.),e2e_seconds=dict(mean=1.,p90=2.,p50=.9,p99=2.4))),window_performance=dict(fixed256_requests=0,output_tokens_per_second=768/900,total_tokens_per_second=100768/900,total_tpgs=100768/1800),native_accounting=dict(complete=False),resource_observation=dict(complete=False,process_restarts=None),verdict='不通过',report_columns=report.asset(self.root/'columns.json'))
        (self.root/'original-audit.json').write_text(json.dumps(dict(kind='synthetic_cpu_only_report_fixture')))
        self.point['audit']=report.asset(self.root/'original-audit.json');self.point['audit_sha256']=self.point['audit']['sha256']
        self.value=dict(status='INDEPENDENTLY_VERIFIED',points=[self.point],scope='Synthetic report-format fixture, not actual measured model data')
        self.data=self.root/'data.json';self.data.write_text(json.dumps(dict(business_current_standard_evidence=self.point),ensure_ascii=False))
        anchor=report.case_anchor(self.point);md='**'+anchor+'**\n\n';body='<strong>'+anchor+'</strong>'
        for t in report.speed_tables(self.point):
            md+='| '+' | '.join(t['headers'])+' |\n| '+' | '.join('---' for _ in t['headers'])+' |\n'
            md+='| '+' | '.join(report.display(v) for v in t['rows'][0])+' |\n\n'
            body+='<table><tr>'+''.join('<th>'+html.escape(h)+'</th>' for h in t['headers'])+'</tr><tr>'+''.join('<td>'+html.escape(report.display(v))+'</td>' for v in t['rows'][0])+'</tr></table>'
        self.md=self.root/'report.md';self.md.write_text(md);self.html=self.root/'report.html';self.html.write_text('<html><body>'+body+'</body></html>')
        self.pdf=self.root/'report.pdf';self.pdf.write_bytes(b'%PDF-CPU-artifact-placeholder-NOT-render-qualified')
        self.ack=self.root/'ack.json'
    def files(self):return {k:report.asset(v) for k,v in dict(md=self.md,html=self.html,pdf=self.pdf).items()}
    def test_correct_visible_tables_acknowledge_exact_data_and_three_artifacts(self):
        row=report.speed_tables(self.point)[0]['rows'][0]
        self.assertEqual(row,['100000',21,100.,200.,20.,40.,1.,2.,'是'])
        report.acknowledge(self.value,report.asset(self.data),self.files(),self.ack)
        a=json.loads(self.ack.read_text());self.assertEqual(a['audit'],self.point['audit']);self.assertEqual(set(a['files']),{'md','html','pdf'})
        report.acknowledge(self.value,report.asset(self.data),self.files(),self.ack)
    def test_new_concurrency_is_rendered_without_relabelling_legacy_result(self):
        changed=copy.deepcopy(self.point)
        changed.update(case_id='standard-i100000-o768-c261',concurrency=261)
        self.assertEqual(report.speed_tables(changed)[0]['rows'][0][1],261)
        self.assertIn('c261',report.case_anchor(changed))
        self.assertEqual(report.speed_tables(self.point)[0]['rows'][0][1],21)
        changed['concurrency']=351
        with self.assertRaises(AssertionError):report.speed_tables(changed)
    def test_wrong_visible_number_cannot_be_hidden_by_correct_json_and_marker(self):
        self.html.write_text(self.html.read_text().replace('<td>100.00</td>','<td>999.00</td>',1))
        with self.assertRaisesRegex(AssertionError,'HTML'):report.acknowledge(self.value,report.asset(self.data),self.files(),self.ack)
        self.assertFalse(self.ack.exists())
    def test_changed_column_or_wrong_published_identity_never_unlocks_next_case(self):
        self.md.write_text(self.md.read_text().replace('固定256数','invented column',1))
        with self.assertRaisesRegex(AssertionError,'Markdown'):report.acknowledge(self.value,report.asset(self.data),self.files(),self.ack)
        self.assertFalse(self.ack.exists());v=json.loads(self.data.read_text());v['business_current_standard_evidence']['identity']['deployment_id']='another';self.data.write_text(json.dumps(v))
        with self.assertRaisesRegex(AssertionError,'Published'):report.acknowledge(self.value,report.asset(self.data),self.files(),self.ack)
        self.assertFalse(self.ack.exists())
    def test_later_generation_preserves_first_receipt_and_rechecks_original_artifacts(self):
        first=report.acknowledge(self.value,report.asset(self.data),self.files(),self.ack);original=self.ack.read_bytes()
        new=self.root/'later';new.mkdir();files={}
        for ext,source in dict(md=self.md,html=self.html,pdf=self.pdf).items():
            target=new/source.name;target.write_bytes(source.read_bytes()+b'\nLater case material');files[ext]=report.asset(target)
        data=new/'data.json';data.write_bytes(self.data.read_bytes())
        self.assertEqual(report.acknowledge(self.value,report.asset(data),files,self.ack),first)
        self.assertEqual(self.ack.read_bytes(),original)
        self.html.write_text('Changed old report')
        with self.assertRaises(AssertionError):report.acknowledge(self.value,report.asset(data),files,self.ack)
if __name__=='__main__':unittest.main()
