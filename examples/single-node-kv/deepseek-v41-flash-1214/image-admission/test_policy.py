#!/usr/bin/env python3
"""Boundary and concurrency checks using the deployed ASGI policy and a fake backend."""

import asyncio
from base64 import b64decode, b64encode
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import struct
import sys
from unittest.mock import AsyncMock, patch
import zlib

import httpx
from PIL import Image

from admission import create_app

LIMIT = 50331648
IMAGE_LIMIT = 32 * 1024**2
TOTAL_IMAGES_LIMIT = 64 * 1024**2
MESSAGES = "/v1/messages"
MODEL = "deepseek-ai/DeepSeek-V4.1-Flash-1214"


def chunk(kind, content):
    return struct.pack("!I", len(content)) + kind + content + struct.pack("!I", zlib.crc32(kind + content))


def png(width, height, exact=None):
    header = struct.pack("!IIBBBBB", width, height, 8, 0, 0, 0, 0)
    stream = zlib.compressobj()
    compressed = b"".join(stream.compress(bytes(width + 1)) for _ in range(height)) + stream.flush()
    data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", compressed)
    if exact:
        length = exact - len(data) - 24
        assert length >= 0
        data += chunk(b"tEXt", b"proof\0" + b"x" * (length - 6))
    return data + chunk(b"IEND", b"")


def block(data):
    return {"type": "image", "source": {
        "type": "base64", "media_type": "image/png", "data": b64encode(data).decode("ascii"),
    }}


def payload(images):
    chunks = [images[:len(images)//2], images[len(images)//2:]]
    return {"model": MODEL, "max_tokens": 256, "messages": [
        {"role": "user", "content": [*part, {"type": "text", "text": "Describe the images."}]}
        for part in chunks
    ]}


async def main(output):
    app = create_app()
    received = []
    outcome = {}
    blocked = asyncio.Event()
    all_forwarded = asyncio.Event()
    parallel = 24
    spill_image = png(1, 1, 2 * 1024 * 1024)
    max_image = png(1, 1, IMAGE_LIMIT)
    extra_image = png(1, 1, IMAGE_LIMIT + 1)

    async def backend(request):
        identity = request.headers.get("x-test-case")
        received.append(identity)
        if identity and identity.startswith("active-"):
            if sum(value is not None and value.startswith("active-") for value in received) == parallel:
                all_forwarded.set()
            await blocked.wait()
        if identity == "large-inline-media":
            images = [
                item["source"] for message in json.loads(request.content)["messages"]
                for item in message["content"] if item["type"] == "image"
            ]
            assert len(images) == 10 and all(image["type"] == "base64" for image in images)
            assert all(b64decode(image["data"]) == spill_image for image in (images[0], images[-1]))
        if identity == "format-over-declared-mime":
            image = json.loads(request.content)["messages"][1]["content"][0]
            assert image["source"]["media_type"] == "image/png"
        if identity == "url-aggregate-64MiB":
            images = [item["source"] for message in json.loads(request.content)["messages"]
                      for item in message["content"] if item["type"] == "image"]
            assert len(images) == 2 and all(image["type"] == "base64" and b64decode(image["data"]) == max_image
                                             for image in images)
        data = json.dumps({"protocol": "backend", "body_sha256": sha256(request.content).hexdigest()}).encode()
        return httpx.Response(200, headers={"Content-Type": "application/json"}, stream=httpx.ByteStream(data))

    async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.MockTransport(backend)) as origin:
        app.state.upstream = origin
        origin.base_url = httpx.URL("http://localhost")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            async def case(name, body, status, *, route=MESSAGES, encoded=False, contains=None, expected_body=None):
                data = body if encoded else json.dumps(body, ensure_ascii=False).encode()
                reply = await client.post(route, content=data, headers={
                    "Content-Type": "application/json", "X-Test-Case": name,
                })
                result = reply.json()
                assert reply.status_code == status, (name, reply.status_code, result)
                if status == 200:
                    assert received.count(name) == 1
                    if expected_body != "rewritten":
                        expected = data if expected_body is None else expected_body
                        assert result["body_sha256"] == sha256(expected).hexdigest()
                else:
                    assert name not in received
                    if contains is not None:
                        assert contains in result["error"]["message"]
                outcome[name] = {"status": reply.status_code, "request_bytes": len(data), "passed": True}

            small = block(png(1, 1))
            full = block(png(4096, 4096))
            await case("text", payload([]), 200)
            await case("one", payload([small]), 200)
            await case("10", payload([small] * 10), 200)
            await case("14-8192", payload([block(png(8192, 1))] + [small] * 13), 200)
            await case("14-8193", payload([block(png(8193, 1))] + [small] * 13), 400, contains="8192px")
            await case("15-4096", payload([full] + [small] * 14), 200)
            await case("15-4097", payload([block(png(1, 4097))] + [small] * 14), 400, contains="4096px")
            await case("600-largest-edges", payload([full] * 600), 200)
            await case("601-across-messages", payload([small] * 601), 400, contains="maximum is 600")
            await case("32MiB-inline-image", payload([block(max_image)]), 200, expected_body="rewritten")
            await case("32MiB-inline-image-plus-one", payload([block(extra_image)]), 400, contains="33554432 bytes")
            raw = json.dumps(payload([])).encode()
            normalized = json.dumps(payload([]), ensure_ascii=False, separators=(",", ":")).encode()
            await case("48MiB-body", raw + b" " * (LIMIT - len(raw)), 200, encoded=True, expected_body=normalized)
            await case("48MiB-body-plus-one", raw + b" " * (LIMIT + 1 - len(raw)), 413, encoded=True, contains="50331648 bytes")
            await case("invalid-image", payload([block(b"not an image")]), 400, contains="cannot be decoded")
            for format_name, mime, status in (("JPEG", "image/jpeg", 200), ("GIF", "image/gif", 200),
                                              ("WEBP", "image/webp", 200), ("BMP", "image/bmp", 400)):
                stream = BytesIO()
                Image.new("RGB", (2, 2), "red").save(stream, format=format_name)
                fixture = block(stream.getvalue())
                fixture["source"]["media_type"] = mime
                await case(f"format-{format_name.lower()}", payload([fixture]), status)
            wrong_mime = block(png(1, 1))
            wrong_mime["source"]["media_type"] = "image/jpeg"
            await case("format-over-declared-mime", payload([wrong_mime]), 200, expected_body="rewritten")
            assistant = payload([small])
            assistant["messages"][1]["role"] = "assistant"
            await case("assistant-image", assistant, 400, contains="assistant messages")

            openai = {"model": MODEL, "messages": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + small["source"]["data"]}}
            ]}]}
            await case("openai-image", openai, 200, route="/v1/chat/completions")
            await case("anthropic-count", payload([full] * 600), 200, route="/v1/messages/count_tokens")
            nested = {"type": "tool_result", "tool_use_id": "fixture", "content": [small] * 601}
            await case("nested-tool-images", payload([nested]), 400, contains="maximum is 600")
            remote = {"type": "image", "source": {"type": "url", "url": "http://127.0.0.1/fixture.png"}}
            await case("nonpublic-http-url", payload([remote]), 400, contains="public address")
            endpoint = "https://image.example/"

            def url_block(url):
                return {"type": "image", "source": {"type": "url", "url": url}}

            exact_url = endpoint + "a" * (8192 - len(endpoint))
            await case("url-8193", payload([url_block(exact_url + "a")]), 400, contains="8192 characters")

            async def external(request):
                data = {"oversize": extra_image, "small": png(1, 1)}.get(request.url.path[1:], max_image)
                return httpx.Response(200, content=data, headers={"content-type": "application/octet-stream"})

            async with httpx.AsyncClient(transport=httpx.MockTransport(external)) as images:
                app.state.image_client = images
                with patch("admission.public_target", new=AsyncMock(return_value="93.184.216.34")):
                    await case("url-8192-and-32MiB", payload([url_block(exact_url)]), 200, expected_body="rewritten")
                    await case("url-32MiB-plus-one", payload([url_block(endpoint + "oversize")]),
                               400, contains="33554432 bytes")
                    at_limit = [url_block(endpoint + "fixture.png")] * (TOTAL_IMAGES_LIMIT // IMAGE_LIMIT)
                    await case("url-aggregate-64MiB", payload(at_limit), 200, expected_body="rewritten")
                    await case("url-aggregate-64MiB-over", payload(at_limit + [url_block(endpoint + "small")]),
                               400, contains="67108864 decoded bytes")
            await case("large-inline-media", payload([block(spill_image)] * 10), 200, expected_body="rewritten")

            running = [asyncio.create_task(case(f"active-{index}", payload([small]), 200)) for index in range(parallel)]
            try:
                await asyncio.wait_for(all_forwarded.wait(), timeout=30)
                await case("text-while-images-active", payload([]), 200)
            finally:
                blocked.set()
            await asyncio.gather(*running)

    output.write_text(json.dumps(outcome, indent=2, sort_keys=True) + "\n")
    print(f"{len(outcome)} image admission checks passed", flush=True)


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1])))
