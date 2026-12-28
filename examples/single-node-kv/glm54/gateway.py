"""One public port for the GLM-5.4 instance, API and Prometheus routes."""
import asyncio
from pathlib import Path

import messages
import base64
import json
import io
from PIL import Image, UnidentifiedImageError
import os
import hmac

from aiohttp import ClientConnectionError, ClientSession, ClientTimeout, TCPConnector, web

UPSTREAM = 'http://127.0.0.1:19181'
NODES = {'nodeA': UPSTREAM}
if os.environ.get('DUAL') == '1':
    NODES['nodeB'] = 'http://127.0.0.1:19182'
EFFORT = {'low': 'low', 'medium': 'low', 'high': 'high'}
DROP = {'content-length', 'transfer-encoding', 'content-encoding', 'connection', 'host','authorization','x-api-key'}


def adapt(data):
    config = data.get('output_config') or {}
    effort = config.get('effort', data.get('reasoning_effort'))
    template = data.get('chat_template_kwargs') or {}
    if 'thinking' in template:
        value = template.pop('thinking')
        if type(value) is not bool:
            raise ValueError('chat_template_kwargs.thinking must be boolean')
        template.setdefault('enable_thinking',value)
    enabled = ((data.get('thinking') or {}).get('type') != 'disabled'
               and template.get('enable_thinking', True))
    level = EFFORT.get(effort, 'max') if enabled else 'off'
    if config:
        config.pop('effort', None)
        if not config:
            data.pop('output_config')
    if enabled:
        data['reasoning_effort'] = level
    else:
        data.pop('reasoning_effort', None)
        data.setdefault('chat_template_kwargs', {})['enable_thinking'] = False
    return level


def images(data):
    count = 0
    for message in data.get('messages', []):
        content = message.get('content', [])
        if not isinstance(content, list):
            continue
        for part in content:
            if part.get('type') not in ('image_url','image'):
                continue
            count += 1
            if count > 10:
                raise ValueError('at most 10 images per request')
            if part['type'] == 'image':
                image = part.get('source',{}).get('data','')
            else:
                url = part.get('image_url',{}).get('url','')
                if not url.startswith('data:image/') or ';base64,' not in url:
                    raise ValueError('supply inline base64 images')
                image = url.split(';base64,',1)[1]
            blob = base64.b64decode(image,validate=True)
            if len(blob) > 10000000:
                raise ValueError('individual image exceeds 10 MB')
            with Image.open(io.BytesIO(blob)) as im:
                w,h = im.size
                if im.format not in ('PNG','JPEG','WEBP') or getattr(im,'is_animated',False):
                    raise ValueError('only static PNG, JPEG and WebP images')
                if min(w,h)<15 or w>7680 or h>4320 or max(w,h)>min(w,h)*200:
                    raise ValueError('image outside dimension limits')
                im.verify()
    return count


async def clients(app):
    async with ClientSession(connector=TCPConnector(limit=2048,force_close=True),
                             timeout=ClientTimeout(total=7200)) as client:
        app['client'] = client
        yield


class Admission:
    """Apply a new in-flight limit only between workloads, including queueing in TTFT."""
    def __init__(self):
        self.active = dict.fromkeys(NODES, 0)
        self.pending = 0
        self.semaphore = None

    async def forward(self, req, path, headers, raw, anthropic, level):
        if not self.pending:
            config = Path('max-inflight')
            limit = int(config.read_text()) if config.exists() else 2048
            if limit < 1:
                raise web.HTTPServiceUnavailable()
            self.semaphore = asyncio.Semaphore(limit)
        self.pending += 1
        try:
            async with self.semaphore:
                node = min(self.active, key=self.active.get)
                self.active[node] += 1
                try:
                    return await forward(req, path, headers, raw, anthropic, level, NODES[node])
                finally:
                    self.active[node] -= 1
                    self.active[node] = self.active.pop(node)
        finally:
            self.pending -= 1


async def proxy(req):
    if req.remote not in ('127.0.0.1', '::1'):
        expected = req.app['api_key']
        supplied = req.headers.get('Authorization', '').removeprefix('Bearer ') or req.headers.get('x-api-key','')
        if not expected or not hmac.compare_digest(supplied.encode(),expected.encode()):
            raise web.HTTPUnauthorized()
    path = req.path
    if path.startswith('/metrics/'):
        node = path.removeprefix('/metrics/')
        if node not in NODES:
            raise web.HTTPNotFound()
        try:
            return await forward(req, '/metrics', {}, b'', False, None, NODES[node])
        except (ClientConnectionError, TimeoutError):
            raise web.HTTPServiceUnavailable()
    if path not in {'/metrics','/health','/v1/models','/v1/chat/completions',
                    '/v1/messages','/v1/completions','/v1/messages/count_tokens',
                    '/tokenize','/detokenize'}:
        raise web.HTTPNotFound()
    headers = {k:v for k,v in req.headers.items() if k.lower() not in DROP}
    anthropic = path == '/v1/messages'
    raw = await req.read()
    level = None
    if raw and path in ('/v1/messages','/v1/chat/completions'):
        try:
            data = json.loads(raw)
            images(data)
            level = adapt(data)
            if anthropic:
                path = '/v1/chat/completions'
                data = messages.convert(data)
            raw = json.dumps(data,ensure_ascii=False).encode()
        except (KeyError,TypeError,AttributeError,ValueError,UnidentifiedImageError,Image.DecompressionBombError,OSError):
            return web.json_response({'error':{'message':'invalid request or image outside policy'}},status=400)
    if path=='/health':
        try:
            for endpoint in NODES.values():
                async with req.app['client'].get(endpoint+'/health', timeout=4) as health:
                    if health.status != 200:
                        return web.json_response({'ready':False},status=health.status)
            return web.json_response({'ready':True})
        except (ClientConnectionError,OSError,TimeoutError):
            return web.json_response({'ready':False},status=503)
    try:
        if path in ('/v1/chat/completions','/v1/completions'):
            return await req.app['admission'].forward(req, path, headers, raw, anthropic, level)
        return await forward(req, path, headers, raw, anthropic, level)
    except ClientConnectionError:
        raise web.HTTPServiceUnavailable()


async def forward(req, path, headers, raw, anthropic, level, upstream=UPSTREAM):
    async with req.app['client'].request(req.method, upstream+path, params=req.query,
                                         headers=headers, data=raw) as res:
        if anthropic:
            return await messages.messages(req,res,level)
        out = web.StreamResponse(status=res.status, headers={
            k:v for k,v in res.headers.items() if k.lower() not in DROP})
        if level:
            out.headers['X-GLM-Effort'] = level
        await out.prepare(req)
        async for chunk in res.content.iter_any():
            await out.write(chunk)
        await out.write_eof()
        return out


if __name__ == '__main__':
    app = web.Application(client_max_size=48*1024*1024)
    app['admission'] = Admission()
    app['api_key'] = os.environ.get('GLM_API_KEY','')
    app.cleanup_ctx.append(clients)
    app.router.add_route('*','/{tail:.*}',proxy)
    web.run_app(app,host=os.environ.get('BIND_HOST','0.0.0.0'),port=18080,
                handler_cancellation=True,access_log=None)
