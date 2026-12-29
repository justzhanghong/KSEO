"""CPU checks for the Day0 GLM gateway and measurement adapter."""
import base64
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest

from PIL import Image
import audit
import gateway
import messages


class Day0Tests(unittest.TestCase):
    def test_gateway_clients(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'gateway.clients'
            self.assertEqual({str(a) for a in gateway.trusted_clients(path)}, {'127.0.0.1','::1'})
            path.write_text('# NAT\n192.0.2.1\n')
            self.assertEqual({str(a) for a in gateway.trusted_clients(path)}, {'127.0.0.1','::1','192.0.2.1'})
            path.write_text('0.0.0.0/0')
            with self.assertRaises(ValueError):
                gateway.trusted_clients(path)

    def test_effort_groups_and_disabled_precedence(self):
        for value,group in [(None,'max'),('low','low'),('medium','low'),('high','high'),
                            ('max','max'),('xhigh','max'),('other','max')]:
            data={'output_config':{'effort':value}}
            self.assertEqual(gateway.adapt(data),group)
            self.assertEqual(data['reasoning_effort'],group)
        data={'thinking':{'type':'disabled'},'output_config':{'effort':'high'}}
        self.assertEqual(gateway.adapt(data),'off')
        self.assertFalse(data['chat_template_kwargs']['enable_thinking'])

    def test_tool_round_trip(self):
        choice={'message':{'content':'','tool_calls':[{'id':'call-1',
                'function':{'name':'lookup','arguments':'{"city":"Tokyo"}'}}]},'finish_reason':'tool_calls'}
        converted=messages.convert_result(dict(choices=[choice],usage=dict(prompt_tokens=64,
            completion_tokens=10,prompt_tokens_details=dict(cached_tokens=32)),model='GLM-5.4',id='a'))
        self.assertEqual(converted['stop_reason'],'tool_use')
        self.assertEqual(converted['usage']['input_tokens'],32)
        self.assertEqual(converted['usage']['cache_read_input_tokens'],32)
        next_turn=dict(model='GLM-5.4',max_tokens=128,messages=[
            dict(role='assistant',content=converted['content']),dict(role='user',content=[
                dict(type='tool_result',tool_use_id='call-1',content='Japan')])])
        request=messages.convert(next_turn)
        self.assertEqual(request['messages'][-1]['tool_call_id'],'call-1')
        self.assertEqual(json.loads(request['messages'][0]['tool_calls'][0]['function']['arguments']),{'city':'Tokyo'})

    def test_image_limits(self):
        def item(fmt='PNG', size=(224,224), length=0, animated=False):
            f = BytesIO()
            image = Image.new('RGB', size, 'red')
            options = dict(save_all=True, append_images=[Image.new('RGB', size, 'blue')]) if animated else {}
            image.save(f, format=fmt, **options)
            blob = f.getvalue().ljust(length, b'\0')
            uri = 'data:image/' + fmt.lower() + ';base64,' + base64.b64encode(blob).decode()
            return dict(type='image_url', image_url=dict(url=uri))

        def request(*parts):
            return dict(messages=[dict(role='user',content=list(parts))])

        webp = item('WEBP')
        self.assertEqual(gateway.images(request(*[webp]*50)), 50)
        history = request(*[webp]*50)
        history['messages'].append(dict(role='user',content=[
            dict(type='tool_result',content=[webp])]))
        with self.assertRaises(ValueError):
            gateway.images(history)
        self.assertEqual(gateway.images(request(item('JPEG',(6000,100)), item('PNG',(100,6000)))), 2)
        self.assertEqual(gateway.images(request(item(length=4_999_999))), 1)
        source = dict(type='base64',media_type='image/webp',data=webp['image_url']['url'].split(',')[1])
        self.assertEqual(gateway.images(request(dict(type='image',source=source))), 1)
        for invalid in [item('PNG',(6001,100)), item('JPEG',(100,6001)),
                        item(length=5_000_000), item('WEBP',animated=True),
                        item('GIF'), dict(type='image',source=dict(source,media_type='image/png'))]:
            with self.assertRaises(ValueError):
                gateway.images(request(invalid))

    def test_shape_audit(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)
            (p/'case.json').write_text(json.dumps([12,100000,768,.95,1,0]))
            sample=dict(ok=True,ttft=1,tpot=48,hit=94976,gap=2,start=5,end=43,
                        usage={'prompt_tokens':100000,'completion_tokens':768,
                               'prompt_tokens_details':{'cached_tokens':94976}})
            (p/'requests.jsonl').write_text((json.dumps(sample)+'\n')*3)
            self.assertTrue(audit.audit(p)['slo'])
            sample['usage']['completion_tokens']=767
            (p/'requests.jsonl').write_text((json.dumps(sample)+'\n')*3)
            self.assertFalse(audit.audit(p).get('slo',False))


if __name__ == '__main__':
    unittest.main()
