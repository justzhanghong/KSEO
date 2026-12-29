"""One public port for the GLM-5.4 instance, API and Prometheus routes."""
import asyncio
from pathlib import Path

import messages
import base64
import json
import io
from PIL import Image, UnidentifiedImageError
import os
from ipaddress import ip_address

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


MAX_IMAGES = 50
IMAGE_BYTES = 5_000_000  # Exclusive, decoded file bytes.
IMAGE_TYPES = {'image/png': 'PNG', 'image/jpg': 'JPEG', 'image/jpeg': 'JPEG',
               'image/webp': 'WEBP'}


def image_parts(content):
    if not isinstance(content, list):
        return
    for part in content:
        if part.get('type') == 'tool_result':
            yield from image_parts(part.get('content'))
        elif part.get('type') in ('image_url', 'image'):
            yield part


def check_image(part):
    if part['type'] == 'image':
        source = part['source']
        if source['type'] != 'base64':
            raise ValueError('supply inline base64 images')
        mime, encoded = source['media_type'], source['data']
    else:
        url = part['image_url']['url']
        header, sep, encoded = url.partition(';base64,')
        if not sep or not header.startswith('data:'):
            raise ValueError('supply inline base64 images')
        mime = header[5:]
    if mime not in IMAGE_TYPES or len(encoded) > 4 * ((IMAGE_BYTES + 1) // 3):
        raise ValueError('unsupported format or oversized image')
    blob = base64.b64decode(encoded, validate=True)
    if len(blob) >= IMAGE_BYTES:
        raise ValueError('each image must be smaller than 5 MB')
    with Image.open(io.BytesIO(blob), formats=('PNG', 'JPEG', 'WEBP')) as im:
        if im.format != IMAGE_TYPES[mime] or getattr(im, 'is_animated', False):
            raise ValueError('expected matching static JPEG, PNG or WebP')
        if max(im.size) > 6000:
            raise ValueError('both image dimensions must be at most 6000')
        im.load()


def images(data):
    parts = list(image_parts(data.get('system')))
    for message in data.get('messages', []):
        parts.extend(image_parts(message.get('content')))
    if len(parts) > MAX_IMAGES:
        raise ValueError('at most 50 images per request')
    for part in parts:
        check_image(part)
    return len(parts)


async def clients(app):
    async with ClientSession(connector=TCPConnector(limit=2048,force_close=True),
                             timeout=ClientTimeout(total=7200)) as client:
        app['client'] = client
        yield


def serving_nodes():
    # Keep both metric endpoints addressable during a rolling upgrade.
    marker = Path("maintenance-node")
    try:
        draining = marker.read_text().strip()
    except FileNotFoundError:
        return NODES
    if draining not in NODES or len(NODES) < 2:
        raise web.HTTPServiceUnavailable()
    return {key: url for key, url in NODES.items() if key != draining}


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
                eligible = serving_nodes()
                node = min((key for key in self.active if key in eligible), key=self.active.get)
                self.active[node] += 1
                try:
                    return await forward(req, path, headers, raw, anthropic, level, NODES[node])
                finally:
                    self.active[node] -= 1
                    self.active[node] = self.active.pop(node)
        finally:
            self.pending -= 1


def trusted_clients(path):
    addresses = {ip_address('127.0.0.1'), ip_address('::1')}
    if path.exists():
        for line in path.read_text().splitlines():
            value = line.split('#', 1)[0].strip()
            if value:
                addresses.add(ip_address(value))
    return addresses


async def proxy(req):
    # Only the actual TCP peer is trusted, including for metrics.
    if not req.remote or ip_address(req.remote) not in req.app['clients_allowed']:
        raise web.HTTPForbidden()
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
    if raw and path in ('/v1/messages','/v1/chat/completions','/v1/messages/count_tokens'):
        try:
            data = json.loads(raw)
            images(data)
            if path != '/v1/messages/count_tokens':
                level = adapt(data)
            if anthropic:
                path = '/v1/chat/completions'
                data = messages.convert(data)
            raw = json.dumps(data,ensure_ascii=False).encode()
        except (KeyError,TypeError,AttributeError,ValueError,UnidentifiedImageError,Image.DecompressionBombError,OSError):
            return web.json_response({'error':{'message':'invalid request or image outside policy'}},status=400)
    if path=='/health':
        try:
            for endpoint in serving_nodes().values():
                async with req.app['client'].get(endpoint+'/health', timeout=4) as health:
                    if health.status != 200:
                        return web.json_response({'ready':False},status=health.status)
            return web.json_response({'ready':True})
        except (ClientConnectionError,OSError,TimeoutError):
            return web.json_response({'ready':False},status=503)
    try:
        if path in ('/v1/chat/completions','/v1/completions'):
            return await req.app['admission'].forward(req, path, headers, raw, anthropic, level)
        return await forward(req, path, headers, raw, anthropic, level, next(iter(serving_nodes().values())))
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
    app = web.Application(client_max_size=336_000_000)
    app['admission'] = Admission()
    app['clients_allowed'] = trusted_clients(Path('gateway.clients'))
    app.cleanup_ctx.append(clients)
    app.router.add_route('*','/{tail:.*}',proxy)
    web.run_app(app,host=os.environ.get('BIND_HOST','0.0.0.0'),port=18080,
                handler_cancellation=True,access_log=None)
