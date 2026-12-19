"""ComfyUI gateway node. Credentials and route configuration stay on the backend."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
from urllib.parse import urlencode, urlsplit

import httpx
import keyring
from websockets.asyncio.client import connect

from .gateway_forms import CHAT, EDITS, IMAGES, TRANSCRIBE, VOICE, discover, payload


def settings():
    origin = os.environ["LIVEPEER_INFERENCE_ORIGIN"].rstrip("/")
    parsed = urlsplit(origin)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.query
        or parsed.fragment
        or parsed.path
        or "\\" in origin
    ):
        raise ValueError("Configure an HTTPS gateway origin without a path")
    key = keyring.get_password("livepeer-ai-nodes", origin)
    if not key:
        raise ValueError("Missing inference gateway credential")
    routes = json.loads(os.environ.get("LIVEPEER_INFERENCE_ROUTES", "{}"))
    return origin, {"Authorization": "Bearer " + key}, routes


async def catalog(api, headers, routes):
    async with httpx.AsyncClient(timeout=10, trust_env=False) as assets:
        return await discover(api, assets, headers, routes)


async def public_catalog():
    try:
        origin, headers, routes = await asyncio.to_thread(settings)
        async with httpx.AsyncClient(
            base_url=origin, timeout=10, trust_env=False
        ) as api:
            choices = await catalog(api, headers, routes)
        return {
            "choices": [
                {"label": c["label"], "fields": c["fields"]} for c in choices.values()
            ],
            "message": ""
            if choices
            else "No authorized routes. Check LIVEPEER_INFERENCE_ROUTES.",
        }
    except Exception:
        return {
            "choices": [],
            "message": "Check gateway origin, OS credential and route configuration.",
        }


class DirectSocket(connect):
    def process_redirect(self, exc):
        return exc


async def voice(origin, headers, body):
    url = (
        "wss://"
        + urlsplit(origin).netloc
        + "/v1/realtime?"
        + urlencode({"model": body["model"]})
    )
    async with DirectSocket(url, additional_headers=headers, proxy=None) as ws:
        await ws.send(
            json.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": body["input"]}],
                    },
                }
            )
        )
        await ws.send(json.dumps({"type": "response.create"}))
        pcm = bytearray()
        text = []
        async for raw in ws:
            event = json.loads(raw)
            kind = event["type"]
            if kind == "response.output_audio.delta":
                pcm.extend(base64.b64decode(event["delta"], validate=True))
                if len(pcm) > 16 * 1024 * 1024:
                    raise ValueError("Voice output too large")
            elif kind in {
                "response.output_audio_transcript.delta",
                "response.output_text.delta",
            }:
                text.append(event["delta"])
            elif kind == "response.done":
                if event["response"]["status"] != "completed":
                    raise RuntimeError("Voice response incomplete")
                return {"text": "".join(text), "pcm": pcm}
            elif kind == "error":
                raise RuntimeError("Voice session failed")
    raise RuntimeError("Voice connection closed")


async def invoke(api, origin, headers, routes, app, values, image=None, audio=None):
    choices = await catalog(api, headers, routes)
    if app not in choices:
        raise ValueError("Unavailable model or operation. Refresh the model list.")
    choice = choices[app]
    body = payload(choice, values)
    path = choice["path"]
    if path == VOICE:
        return await voice(origin, headers, body)
    if path in {EDITS, TRANSCRIBE}:
        if path == TRANSCRIBE:
            if audio is None:
                raise ValueError("Connect an AUDIO input")
            from .creative_remote import _wav_bytes

            upload = {"file": ("input.wav", _wav_bytes(audio), "audio/wav")}
        else:
            if image is None or len(image) != 1:
                raise ValueError("Connect a single IMAGE input")
            from PIL import Image

            buffer = io.BytesIO()
            Image.fromarray(
                (image[0].clamp(0, 1).cpu().numpy() * 255).astype("uint8")
            ).save(buffer, "PNG")
            upload = {"image": ("input.png", buffer.getvalue(), "image/png")}
        body.pop(next(iter(upload)))
        response = await api.post(
            path, headers=headers, data=body, files=upload, follow_redirects=False
        )
    else:
        response = await api.post(
            path, headers=headers, json=body, follow_redirects=False
        )
    response.raise_for_status()
    result = response.json()
    if path == CHAT:
        return {"text": result["choices"][0]["message"]["content"]}
    if path in {IMAGES, EDITS}:
        return {"image": base64.b64decode(result["data"][0]["b64_json"], validate=True)}
    if path == TRANSCRIBE:
        return {"text": result["text"]}
    return {
        "text": "".join(
            part["text"]
            for item in result["output"]
            for part in item.get("content", [])
            if part["type"] == "output_text"
        )
    }


class LivepeerGateway:
    CATEGORY = "Livepeer"
    FUNCTION = "run"
    RETURN_TYPES = ("STRING", "IMAGE", "AUDIO")
    OUTPUT_NODE = True

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {"app": ("STRING", {"default": ""})},
            "optional": {
                "fields": ("STRING", {"default": "{}"}),
                "image": ("IMAGE",),
                "audio": ("AUDIO",),
            },
        }

    async def run(self, app, fields="{}", image=None, audio=None):
        from .creative_remote import _blank, _silent_audio, _tensor
        import numpy as np
        import torch
        from PIL import Image

        origin, headers, routes = await asyncio.to_thread(settings)
        async with httpx.AsyncClient(
            base_url=origin, timeout=120, trust_env=False
        ) as api:
            result = await asyncio.wait_for(
                invoke(
                    api, origin, headers, routes, app, json.loads(fields), image, audio
                ),
                150,
            )
        picture, sound = _blank(), _silent_audio()
        if "image" in result:
            with Image.open(io.BytesIO(result["image"])) as decoded:
                picture = _tensor([np.asarray(decoded.convert("RGB"))])
        if result.get("pcm"):
            samples = torch.frombuffer(result["pcm"], dtype=torch.int16).float() / 32768
            sound = {"waveform": samples.reshape(1, 1, -1), "sample_rate": 24000}
        return result.get("text", ""), picture, sound


NODE_CLASS_MAPPINGS = {"LivepeerGateway": LivepeerGateway}
NODE_DISPLAY_NAME_MAPPINGS = {"LivepeerGateway": "Livepeer · Inference Gateway"}
