#!/usr/bin/env python3
"""Apply the 600-image request contract ahead of the native Dynamo HTTP server."""

import asyncio
from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from contextlib import asynccontextmanager
from dataclasses import dataclass
from io import BytesIO
from ipaddress import ip_address
import json
import os
from pathlib import Path
import socket
from urllib.parse import urljoin

import httpx
from PIL import Image
from starlette.applications import Starlette
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route


POST_PATHS = ("/v1/messages", "/v1/messages/count_tokens", "/v1/chat/completions")
GET_PATHS = ("/health", "/metrics", "/v1/models")
HOP_HEADERS = {
    "connection", "host", "proxy-authenticate", "proxy-authorization", "keep-alive",
    "upgrade", "transfer-encoding", "te", "trailer",
}
IMAGE_FORMATS = {"image/jpeg", "image/png", "image/gif", "image/webp"}


class AdmissionError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class UpstreamStream(StreamingResponse):
    def __init__(self, upstream, headers):
        super().__init__(upstream.aiter_raw(), status_code=upstream.status_code, headers=headers)
        self.upstream = upstream

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.upstream.aclose()


@dataclass
class ImageSource:
    block: dict
    name: str
    kind: str
    data: str
    mime: str | None

    def use_verified_bytes(self, data, mime):
        encoded = b64encode(data).decode("ascii")
        if self.block.get("type") == "image":
            self.block["source"] = {"type": "base64", "media_type": mime, "data": encoded}
        else:
            url = f"data:{mime};base64,{encoded}"
            if isinstance(self.block.get("image_url"), dict):
                self.block["image_url"]["url"] = url
            else:
                self.block["image_url"] = url


def collect_images(body):
    images = []
    messages = body.get("messages")
    if not isinstance(messages, list):
        return images
    for message_index, message in enumerate(messages):
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        pending = [(block, f"messages[{message_index}].content[{index}]") for index, block in enumerate(content)]
        while pending:
            block, path = pending.pop()
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind == "tool_result" and isinstance(block.get("content"), list):
                pending.extend((item, f"{path}.content[{index}]") for index, item in enumerate(block["content"]))
            elif kind in {"image", "image_url", "input_image", "file"} and message.get("role") == "assistant":
                raise AdmissionError(f"{path}: assistant messages cannot contain images")
            elif kind == "image":
                source = block.get("source")
                if isinstance(source, dict) and source.get("type") == "file":
                    raise AdmissionError(f"{path}: Files API references are unavailable on this endpoint")
                if not isinstance(source, dict) or source.get("type") not in {"base64", "url"}:
                    raise AdmissionError(f"{path}: invalid image source")
                is_base64 = source["type"] == "base64"
                data = source.get("data" if is_base64 else "url")
                if not isinstance(data, str):
                    raise AdmissionError(f"{path}: missing image data or URL")
                images.append(ImageSource(block, path, source["type"], data, source.get("media_type")))
            elif kind in {"image_url", "input_image"}:
                source = block.get("image_url")
                url = source.get("url") if isinstance(source, dict) else source
                if not isinstance(url, str):
                    raise AdmissionError(f"{path}: missing image URL")
                kind = "data_url" if url.startswith("data:") else "url"
                images.append(ImageSource(block, path, kind, url, None))
            elif kind == "file":
                file = block.get("file", block)
                if not isinstance(file, dict):
                    raise AdmissionError(f"{path}: invalid file content")
                data = file.get("file_data")
                if not isinstance(data, str) or not data.startswith("data:"):
                    raise AdmissionError(f"{path}: Files API references are unavailable on this endpoint")
                block.clear()
                block.update(type="image_url", image_url={"url": data})
                images.append(ImageSource(block, path, "file_data", data, None))
    return images


def normalize_mime(value):
    mime = value.split(";", 1)[0].strip().lower() if isinstance(value, str) else ""
    return "image/jpeg" if mime == "image/jpg" else mime


def decode_inline(image, max_bytes):
    value = image.data
    mime = image.mime
    if image.kind in {"data_url", "file_data"}:
        header, separator, value = value.partition(",")
        if not separator or not header.lower().endswith(";base64"):
            raise AdmissionError(f"{image.name}: image data URL must use base64")
        mime = header[5:].split(";", 1)[0]
    if len(value) > ((max_bytes + 2) // 3) * 4:
        raise AdmissionError(f"{image.name}: image exceeds {max_bytes} bytes")
    try:
        return b64decode(value, validate=True), mime
    except (ValueError, Base64Error) as error:
        raise AdmissionError(f"{image.name}: invalid base64 image") from error


def verify_image(data, name, edge, max_bytes):
    if len(data) > max_bytes:
        raise AdmissionError(f"{name}: image exceeds {max_bytes} bytes")
    try:
        with Image.open(BytesIO(data)) as image:
            width, height = image.size
            actual_type = normalize_mime(Image.MIME.get(image.format))
            if width > edge or height > edge:
                raise AdmissionError(f"{name}: image {width}x{height} exceeds {edge}px per edge")
            image.verify()
    except AdmissionError:
        raise
    except Exception as error:
        raise AdmissionError(f"{name}: image cannot be decoded") from error
    if actual_type not in IMAGE_FORMATS:
        raise AdmissionError(f"{name}: image format must be JPEG, PNG, GIF, or WebP")
    return actual_type


async def public_target(url, timeout):
    if url.scheme not in {"http", "https"} or not url.host or url.userinfo:
        raise AdmissionError("image URL must be HTTP(S) without embedded credentials")
    port = url.port or (443 if url.scheme == "https" else 80)
    try:
        addresses = await asyncio.wait_for(asyncio.get_running_loop().getaddrinfo(
            url.host, port, type=socket.SOCK_STREAM
        ), timeout)
    except (OSError, TimeoutError) as error:
        raise AdmissionError("image URL host could not be resolved") from error
    candidates = [str(address[4][0]) for address in addresses if ip_address(address[4][0]).is_global]
    if not candidates:
        raise AdmissionError("image URL must resolve to a public address")
    return sorted(set(candidates), key=lambda addr: ip_address(addr).version)[0]


async def fetch_image(client, image, policy):
    url = httpx.URL(image.data)
    seen = set()
    while str(url) not in seen:
        seen.add(str(url))
        target = await public_target(url, policy["download_timeout_seconds"])
        headers = {"Host": url.netloc.decode("ascii"), "Accept": "image/*", "Connection": "close"}
        request = client.build_request("GET", url.copy_with(host=target), headers=headers)
        request.extensions["sni_hostname"] = url.host
        try:
            response = await client.send(request, stream=True)
            try:
                if response.is_redirect and response.headers.get("location"):
                    url = httpx.URL(urljoin(str(url), response.headers["location"]))
                    continue
                response.raise_for_status()
                limit = policy["max_bytes_per_image"]
                if response.headers.get("content-encoding") in (None, "identity") and int(
                    response.headers.get("content-length", 0)
                ) > limit:
                    raise AdmissionError(f"{image.name}: image exceeds {limit} bytes")
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > limit:
                        raise AdmissionError(f"{image.name}: image exceeds {limit} bytes")
                return data
            finally:
                await response.aclose()
        except (httpx.HTTPError, ValueError) as error:
            if isinstance(error, AdmissionError):
                raise
            raise AdmissionError(f"{image.name}: image URL fetch failed") from error
    raise AdmissionError(f"{image.name}: image URL has a redirect loop")


def error_response(path, error):
    kind = "api_error" if error.status >= 500 else "invalid_request_error"
    if path.startswith("/v1/messages"):
        body = {"type": "error", "error": {"type": kind, "message": str(error)}}
    else:
        body = {"error": {"type": kind, "message": str(error), "code": None, "param": None}}
    return JSONResponse(body, status_code=error.status)


async def body_bytes(request, maximum):
    length = request.headers.get("content-length")
    if length is not None and int(length) > maximum:
        raise AdmissionError(f"request body exceeds {maximum} bytes", 413)
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > maximum:
            raise AdmissionError(f"request body exceeds {maximum} bytes", 413)
        data.extend(chunk)
    return bytes(data)


def create_app():
    policy_path = Path(os.environ.get("IMAGE_POLICY_FILE", Path(__file__).with_name("policy.json")))
    policy = json.loads(policy_path.read_text())
    origin = os.environ.get("DYNAMO_UPSTREAM", "http://127.0.0.1:19182")
    @asynccontextmanager
    async def lifespan(app):
        async with (
            httpx.AsyncClient(base_url=origin, timeout=httpx.Timeout(3600, connect=3), trust_env=False,
                              limits=httpx.Limits(max_connections=None, max_keepalive_connections=64)) as upstream,
            httpx.AsyncClient(timeout=policy["download_timeout_seconds"], trust_env=False, follow_redirects=False,
                              limits=httpx.Limits(max_connections=None)) as client,
        ):
            app.state.upstream = upstream
            app.state.image_client = client
            yield

    async def proxy(request):
        state = request.app.state
        url = request.url.path
        body = None

        try:
            if request.method == "POST":
                if request.headers.get("content-encoding", "").lower() not in {"", "identity"}:
                    raise AdmissionError("request body must be uncompressed JSON", 415)
                body = await body_bytes(request, policy["max_request_body_bytes"])
                try:
                    record = await asyncio.to_thread(json.loads, body)
                except (ValueError, UnicodeError, RecursionError) as error:
                    raise AdmissionError("request body is not valid JSON") from error
                if not isinstance(record, dict):
                    raise AdmissionError("request body must be a JSON object")
                images = collect_images(record)
                if len(images) > policy["max_images"]:
                    raise AdmissionError(f"request has {len(images)} images; maximum is {policy['max_images']}")
                rewritten = False
                if images:
                    small = len(images) <= policy["small_set_max_images"]
                    edge = policy["small_set_max_edge_px"] if small else policy["large_set_max_edge_px"]
                    total_image_bytes = 0
                    for image in images:
                        if image.kind == "url":
                            if len(image.data) > policy["max_image_url_chars"]:
                                raise AdmissionError(f"{image.name}: image URL exceeds {policy['max_image_url_chars']} characters")
                            try:
                                data = await asyncio.wait_for(
                                    fetch_image(state.image_client, image, policy),
                                    timeout=policy["download_timeout_seconds"],
                                )
                            except httpx.InvalidURL as error:
                                raise AdmissionError(f"{image.name}: invalid image URL") from error
                            except asyncio.TimeoutError as error:
                                raise AdmissionError(f"{image.name}: image URL download exceeded {policy['download_timeout_seconds']} seconds") from error
                            mime = None
                        else:
                            data, mime = await asyncio.to_thread(decode_inline, image, policy["max_bytes_per_image"])
                        actual_type = await asyncio.to_thread(
                            verify_image, data, image.name, edge, policy["max_bytes_per_image"],
                        )
                        total_image_bytes += len(data)
                        if total_image_bytes > policy["max_total_image_bytes"]:
                            raise AdmissionError(f"request images exceed {policy['max_total_image_bytes']} decoded bytes")
                        if image.kind in {"url", "file_data"} or normalize_mime(mime) != actual_type:
                            await asyncio.to_thread(image.use_verified_bytes, data, actual_type)
                            rewritten = True
                if rewritten or len(body) > policy["compact_json_threshold_bytes"]:
                    body = await asyncio.to_thread(
                        lambda: json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode()
                    )

            forwarded = [(key, value) for key, value in request.headers.items()
                         if key.lower() not in HOP_HEADERS | {"content-length"}]
            upstream = state.upstream.build_request(request.method, url, params=request.query_params,
                                                    headers=forwarded, content=body)
            response = await state.upstream.send(upstream, stream=True)
        except AdmissionError as error:
            return error_response(url, error)
        except ClientDisconnect:
            return Response(status_code=499)
        except httpx.RequestError:
            return error_response(url, AdmissionError("Dynamo frontend is not ready", 503))

        headers = {key: value for key, value in response.headers.items() if key.lower() not in HOP_HEADERS}
        return UpstreamStream(response, headers)

    routes = [Route(path, proxy, methods=["POST"]) for path in POST_PATHS]
    routes.extend(Route(path, proxy, methods=["GET"]) for path in GET_PATHS)
    return Starlette(routes=routes, lifespan=lifespan)
