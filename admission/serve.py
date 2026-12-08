#!/usr/bin/env python3
"""Apply the Kimi input contract before relaying to the native model endpoint."""

import argparse
import asyncio
import base64
import binascii
import io
import json
import re
from time import monotonic
from uuid import uuid4

from aiohttp import ClientError, ClientSession, ClientTimeout, TCPConnector, web
from PIL import Image, UnidentifiedImageError
from stream_guard import EventFrames, MAX_EVENT_BYTES, PATHS as STREAM_PATHS, StreamGuard


BODY_LIMIT = 64_000_000
URI_LIMIT = 10_000_000
IMAGE_PATHS = {'/v1/messages', '/v1/messages/count_tokens', '/v1/chat/completions'}
MULTIFRAME = 'Multi-frame images are not supported. Send one single-frame image per image block.'
HOP_HEADERS = {'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization', 'te',
               'trailer', 'transfer-encoding', 'upgrade', 'proxy-connection'}


class AdmissionError(ValueError):
    def __init__(self, message, *, status=400, kind='invalid_request_error'):
        super().__init__(message)
        self.status = status
        self.kind = kind


def body_too_large():
    return AdmissionError(f'Request body exceeds {BODY_LIMIT} bytes.', status=413, kind='request_too_large')


def image_uris(blocks):
    if not isinstance(blocks, list):
        return
    for block in blocks:
        if not isinstance(block, dict):
            continue
        if block.get('type') == 'image':
            source = block.get('source') or {}
            if not isinstance(source, dict) or source.get('type') != 'base64':
                raise AdmissionError('Send image data as inline Base64.')
            media_type, data = source.get('media_type'), source.get('data')
            if not isinstance(media_type, str) or not isinstance(data, str):
                raise AdmissionError('Missing inline Base64 image data.')
            yield f'data:{media_type};base64,{data}'
        elif block.get('type') == 'image_url':
            value = block.get('image_url')
            yield value.get('url') if isinstance(value, dict) else value
        elif block.get('type') == 'tool_result':
            yield from image_uris(block.get('content'))


def inspect_image(uri):
    if not isinstance(uri, str) or not uri.isascii() or not uri.startswith('data:'):
        raise AdmissionError('Send image data as an inline Base64 data URI.')
    if len(uri) > URI_LIMIT:
        raise AdmissionError(f'Image data URI exceeds {URI_LIMIT} bytes.')
    metadata, separator, data = uri.partition(',')
    if not separator or not metadata.endswith(';base64'):
        raise AdmissionError('Invalid inline Base64 image data URI.')
    try:
        encoded = ''.join(data.split())
        with Image.open(io.BytesIO(base64.b64decode(encoded, validate=True))) as image:
            width, height = image.size
            if not 15 <= width <= 4096 or not 15 <= height <= 4096:
                raise AdmissionError('Image width and height must each be between 15 and 4096 pixels.')
            if max(width, height) > 150 * min(width, height):
                raise AdmissionError('Image long side exceeds 150 times its short side.')
            if getattr(image, 'n_frames', 1) != 1:
                raise AdmissionError(MULTIFRAME)
    except (binascii.Error, UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
        raise AdmissionError('Invalid Base64 or image data.') from error


def validate_media(body):
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        return  # Let the native endpoint keep its own JSON and schema error behavior.
    messages = payload.get('messages') if isinstance(payload, dict) else None
    if not isinstance(messages, list):
        return
    for message in messages:
        if isinstance(message, dict):
            for uri in image_uris(message.get('content')):
                inspect_image(uri)


def relay_headers(headers, extra=()):
    nominated = {item.strip().lower() for value in headers.getall('connection', []) for item in value.split(',')}
    excluded = HOP_HEADERS | nominated | set(extra)
    return [(key, value) for key, value in headers.items() if key.lower() not in excluded]


async def read_body(request):
    if request.content_length is not None and request.content_length > BODY_LIMIT:
        raise body_too_large()
    body = bytearray()
    async for chunk in request.content.iter_chunked(256 * 1024):
        if len(body) + len(chunk) > BODY_LIMIT:
            raise body_too_large()
        body.extend(chunk)
    return bytes(body)


def error_response(request, error):
    request_id = request.headers.get('request-id') or request.headers.get('x-request-id') or ''
    if not re.fullmatch(r'[A-Za-z0-9_:.\-]{1,160}', request_id):
        request_id = f'kseo-{uuid4().hex}'
    return web.json_response({'type': 'error', 'error': {'type': error.kind, 'message': str(error)},
                              'request_id': request_id}, status=error.status, headers={'request-id': request_id})


async def relay_events(request, upstream, downstream, mode):
    frames = EventFrames()
    guard = StreamGuard(request.path, mode)
    start = monotonic()
    outcome = 'disconnected'
    try:
        async for chunk in upstream.content.iter_any():
            if guard.bypassed:
                await downstream.write(chunk)
                continue
            for frame in frames.feed(chunk):
                for output in guard.feed(frame):
                    await downstream.write(output)
                if guard.hit and mode == 'abort':
                    upstream.close()
                    for terminal in guard.finish():
                        await downstream.write(terminal)
                    await downstream.write_eof()
                    outcome = 'soft_stop'
                    return
            if guard.bypassed or len(frames.pending) > MAX_EVENT_BYTES:
                guard.bypassed = True
                for output in guard.flush():
                    await downstream.write(output)
                if tail := frames.flush():
                    await downstream.write(tail)
        for output in guard.flush():
            await downstream.write(output)
        if tail := frames.flush():
            await downstream.write(tail)
        await downstream.write_eof()
        outcome = 'native_end' if guard.native_end else 'upstream_incomplete'
    finally:
        trace = request.headers.get('request-id') or request.headers.get('x-request-id') or ''
        row = {'event': 'stream_guard', 'mode': mode, 'path': request.path, 'outcome': outcome,
               'hit': guard.hit, 'bypassed': guard.bypassed, 'usage_available': bool(guard.usage),
               'elapsed_ms': round((monotonic() - start) * 1000)}
        if re.fullmatch(r'[A-Za-z0-9_:.\-]{1,160}', trace):
            row['request_id'] = trace
        print(json.dumps(row, separators=(',', ':')), flush=True)


def create_app(upstream, messages_upstream=None, stream_guard_mode='off'):
    async def session(app):
        timeout = ClientTimeout(total=None, connect=15)
        async with ClientSession(timeout=timeout, auto_decompress=False, connector=TCPConnector(limit=0),
                                 skip_auto_headers={'Accept-Encoding', 'User-Agent', 'Content-Type'}) as client:
            app['backend'] = client
            yield

    async def proxy(request):
        try:
            if request.path in IMAGE_PATHS and request.can_read_body:
                if request.headers.get('content-encoding', 'identity').lower() != 'identity':
                    raise AdmissionError('Send the inference request as UTF-8 JSON.', status=415)
            body = await read_body(request) if request.can_read_body else None
            if body and request.path in IMAGE_PATHS:
                await asyncio.to_thread(validate_media, body)
        except AdmissionError as error:
            return error_response(request, error)
        destination = upstream
        if request.method == 'POST' and request.path == '/v1/messages' and messages_upstream:
            destination = messages_upstream
        try:
            response = await request.app['backend'].request(
                request.method, destination + request.rel_url.raw_path_qs, data=body,
                headers=relay_headers(request.headers, {'host', 'content-length', 'expect'}), allow_redirects=False)
        except ClientError:
            return error_response(request, AdmissionError('Native inference service is unavailable.', status=502,
                                                          kind='api_error'))
        async with response:
            guarded = (stream_guard_mode != 'off' and request.method == 'POST' and request.path in STREAM_PATHS
                       and response.status == 200 and response.content_type == 'text/event-stream'
                       and response.headers.get('content-encoding', 'identity').lower() == 'identity')
            downstream = web.StreamResponse(status=response.status, reason=response.reason,
                                            headers=relay_headers(response.headers, {'content-length'} if guarded else ()))
            await downstream.prepare(request)
            if guarded:
                await relay_events(request, response, downstream, stream_guard_mode)
            else:
                async for chunk in response.content.iter_any():
                    await downstream.write(chunk)
                await downstream.write_eof()
        return downstream

    app = web.Application(client_max_size=BODY_LIMIT)
    app.cleanup_ctx.append(session)
    app.router.add_route('*', '/{tail:.*}', proxy)
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', required=True)
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--upstream', required=True)
    parser.add_argument('--messages-upstream')
    parser.add_argument('--stream-guard-mode', choices=('off', 'observe', 'abort'), default='off')
    args = parser.parse_args()
    messages_upstream = args.messages_upstream.rstrip('/') if args.messages_upstream else None
    app = create_app(args.upstream.rstrip('/'), messages_upstream, args.stream_guard_mode)
    web.run_app(app, host=args.host, port=args.port, access_log=None, handler_cancellation=True)


if __name__ == '__main__':
    main()
