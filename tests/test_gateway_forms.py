import asyncio
import hashlib
import json

import httpx
import pytest

from nodes import gateway_forms as forms, gateway_node as node

ORIGIN = "https://gateway.example"
HEADERS = {"Authorization": "Bearer test-only"}
URL = (
    "https://github.com/eliteprox/comfystream/releases/download/openapi-"
    + "a" * 40
    + "/test.openapi.json"
)


def client(handler):
    return httpx.AsyncClient(base_url=ORIGIN, transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_verified_form(monkeypatch):
    schema = {
        "type": "object",
        "properties": {
            "model": {"const": "demo"},
            "prompt": {"type": "string"},
            "n": {"type": "integer", "const": 1},
        },
        "required": ["model", "prompt"],
    }
    doc = {
        "servers": [{"url": "https://ignored.example"}],
        "paths": {
            forms.IMAGES: {
                "post": {
                    "requestBody": {"content": {"application/json": {"schema": schema}}}
                }
            }
        },
    }
    data = json.dumps(doc).encode()
    pin = {"openapi_url": URL, "sha256": hashlib.sha256(data).hexdigest()}
    monkeypatch.setitem(forms.MANIFEST["models"], "demo", pin)

    def asset(req):
        assert str(req.url) == URL and "authorization" not in req.headers
        return httpx.Response(200, content=data)

    def models(req):
        assert req.headers["authorization"] == HEADERS["Authorization"]
        return httpx.Response(200, json={"data": [{"id": "demo"}]})

    async with client(models) as api, client(asset) as assets:
        assert not await forms.discover(api, assets, HEADERS, {})
        choices = await forms.discover(
            api, assets, HEADERS, {"demo": [forms.IMAGES, "/admin"]}
        )
        (choice,) = choices.values()
        assert [f["name"] for f in choice["fields"]] == ["prompt"]
        assert forms.payload(choice, {"prompt": "cat"}) == {
            "prompt": "cat",
            "model": "demo",
            "n": 1,
        }
        with pytest.raises(ValueError):
            forms.payload(choice, {"model": "other"})
        with pytest.raises(ValueError):
            await forms.document(assets, pin, "https://other.example")
        pin["sha256"] = "0" * 64
        assert not await forms.discover(api, assets, HEADERS, {"demo": [forms.IMAGES]})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "result",
    [
        httpx.Response(200, content=b"x" * (forms.LIMIT + 1)),
        httpx.Response(302, headers={"Location": "https://other.example"}),
    ],
)
async def test_bad_asset(result):
    async with client(lambda r: result) as assets:
        with pytest.raises(ValueError):
            await forms.document(assets, {"openapi_url": URL, "sha256": ""}, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [forms.CHAT, forms.RESPONSES])
async def test_discovery_and_submission(path):
    def handler(req):
        assert req.url.host == "gateway.example"
        if req.method == "GET":
            return httpx.Response(
                200, json={"data": [{"id": "test", "endpoints": [path]}]}
            )
        assert req.url.path == path and json.loads(req.content)["model"] == "test"
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "ok"}}],
                "output": [{"content": [{"type": "output_text", "text": "ok"}]}],
            },
        )

    async with client(handler) as api:
        fields = (
            {"messages": [{"role": "user", "content": "Hi"}]}
            if path == forms.CHAT
            else {"input": "Hi"}
        )
        result = await node.invoke(api, ORIGIN, HEADERS, {}, "test · " + path, fields)
        assert result["text"] == "ok"
        with pytest.raises(ValueError):
            await node.invoke(api, ORIGIN, HEADERS, {}, "forged · " + path, fields)


@pytest.mark.asyncio
async def test_cancel_and_unauthorized():
    async with client(lambda req: httpx.Response(403)) as api:
        with pytest.raises(httpx.HTTPStatusError):
            await node.invoke(api, ORIGIN, HEADERS, {}, "test", {})
    started = asyncio.Event()

    async def handler(req):
        if req.method == "GET":
            return httpx.Response(
                200, json={"data": [{"id": "test", "endpoints": [forms.RESPONSES]}]}
            )
        started.set()
        await asyncio.sleep(30)

    async with client(handler) as api:
        task = asyncio.create_task(
            node.invoke(
                api, ORIGIN, HEADERS, {}, "test · /v1/responses", {"input": "Hi"}
            )
        )
        await asyncio.wait_for(started.wait(), 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_voice_turn(monkeypatch):
    from contextlib import asynccontextmanager

    sent = []

    class Session:
        async def send(self, text):
            sent.append(json.loads(text)["type"])

        async def __aiter__(self):
            yield json.dumps({"type": "response.output_audio.delta", "delta": "AAE="})
            yield json.dumps(
                {"type": "response.output_audio_transcript.delta", "delta": "OK"}
            )
            yield json.dumps(
                {"type": "response.done", "response": {"status": "completed"}}
            )

    @asynccontextmanager
    async def connect(url, additional_headers, proxy):
        assert url == "wss://gateway.example/v1/realtime?model=voice-agent"
        assert additional_headers == HEADERS
        yield Session()

    monkeypatch.setattr(node, "DirectSocket", connect)
    result = await node.voice(
        ORIGIN, HEADERS, {"model": "voice-agent", "input": "hello"}
    )
    assert result == {"text": "OK", "pcm": b"\x00\x01"}
    assert sent == ["conversation.item.create", "response.create"]


def test_external_schema_reference_denied():
    schema = {
        "properties": {
            "model": {"const": "test"},
            "prompt": {"$ref": "https://ignored.example/field"},
        }
    }
    doc = {
        "paths": {
            forms.IMAGES: {
                "post": {
                    "requestBody": {"content": {"application/json": {"schema": schema}}}
                }
            }
        }
    }
    with pytest.raises(ValueError):
        forms.operation("test", forms.IMAGES, doc)


@pytest.mark.asyncio
async def test_no_gateway_redirects():
    def handler(request):
        assert request.url.host == "gateway.example"
        return httpx.Response(307, headers={"Location": "https://other.example"})

    async with client(handler) as api:
        with pytest.raises(httpx.HTTPStatusError):
            await node.invoke(api, ORIGIN, HEADERS, {}, "test", {})
