"""Trusted gateway discovery and request contracts. No schema controls the destination."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import httpx
from jsonschema import Draft202012Validator

from .form_schema import _coerce, _fields, _resolve

MANIFEST = json.loads(Path(__file__).with_name("gateway_manifest.json").read_bytes())
CHAT = "/v1/chat/completions"
RESPONSES = "/v1/responses"
VOICE = "/v1/realtime"
IMAGES = "/v1/images/generations"
EDITS = "/v1/images/edits"
TRANSCRIBE = "/v1/audio/transcriptions"
MEDIA = {IMAGES, EDITS, TRANSCRIBE}
LIMIT = 1024 * 1024
ASSET = re.compile(
    r"https://github\.com/eliteprox/comfystream/releases/download/openapi-[a-f0-9]{40}/[\w.-]+\.openapi\.json"
)


async def document(client, pin, advertised):
    url = pin["openapi_url"]
    if not ASSET.fullmatch(url) or (advertised is not None and advertised != url):
        raise ValueError("Untrusted schema")
    for _ in range(2):
        async with client.stream("GET", url, follow_redirects=False) as response:
            if response.is_redirect:
                target = httpx.URL(response.headers["location"])
                if (
                    target.scheme != "https"
                    or target.host != "release-assets.githubusercontent.com"
                    or target.port is not None
                    or target.userinfo
                ):
                    raise ValueError("Untrusted asset host")
                url = str(target)
                continue
            response.raise_for_status()
            raw = bytearray()
            async for chunk in response.aiter_bytes(65536):
                if len(raw) + len(chunk) > LIMIT:
                    raise ValueError("Schema too large")
                raw.extend(chunk)
            if hashlib.sha256(raw).hexdigest() != pin["sha256"]:
                raise ValueError("Schema digest mismatch")
            return json.loads(raw)
    raise ValueError("Too many redirects")


def _safe(node):
    if isinstance(node, list):
        return all(_safe(item) for item in node)
    if isinstance(node, dict):
        if any(k in node for k in ("$ref", "$dynamicRef", "$id", "$recursiveRef")):
            return False
        return all(_safe(v) for v in node.values())
    return True


def operation(model, path, doc):
    # Text and voice are gateway-native subsets. The runner's WebRTC paths are not gateway paths.
    schema: dict
    media = "application/json"
    if path in MEDIA:
        content = doc["paths"][path]["post"]["requestBody"]["content"]
        if path in {TRANSCRIBE, EDITS}:
            media = "multipart/form-data"
        schema = dict(_resolve(content[media]["schema"], doc, ()))
        props = {k: _resolve(v, doc, ()) for k, v in schema["properties"].items()}
        if props["model"].get("const") != model:
            raise ValueError("Schema model mismatch")
        if path == IMAGES and "size" in props:
            props.pop("width", None)
            props.pop("height", None)
        schema["properties"] = props
        if not _safe(schema):
            raise ValueError("Unresolved reference")
    else:
        field = "messages" if path == CHAT else "input"
        spec = {"type": "string", "minLength": 1}
        if path == CHAT:
            spec = {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "required": ["role", "content"],
                    "properties": {
                        "role": {"enum": ["user", "assistant", "system"]},
                        "content": {"type": "string"},
                    },
                },
                "default": [{"role": "user", "content": "Hello"}],
            }
        schema = {
            "type": "object",
            "required": ["model", field],
            "properties": {"model": {"const": model}, field: spec},
        }
    schema["additionalProperties"] = False
    constants = {k: v["const"] for k, v in schema["properties"].items() if "const" in v}
    fields = [
        f
        for f in _fields(schema)
        if f["name"] not in constants
        and not (media == "multipart/form-data" and f["name"] in {"file", "image"})
    ]
    for f in fields:
        if f["type"] == "json":
            f["multiline"] = True
    return {
        "label": f"{model} · {path}",
        "model": model,
        "path": path,
        "fields": fields,
        "constants": constants,
        "schema": schema,
        "media": media,
    }


async def discover(api, assets, headers, configured):
    response = await api.get("/v1/models", headers=headers, follow_redirects=False)
    response.raise_for_status()
    choices = {}
    rows = response.json()["data"]
    seen = set()
    for row in rows:
        model = row["id"]
        if model in seen:
            raise ValueError("Ambiguous model")
        seen.add(model)
        paths = row.get("endpoints", configured.get(model, []))
        if not isinstance(paths, list):
            continue
        pin = MANIFEST["models"].get(model)
        doc = None
        for path in paths:
            if not isinstance(path, str) or path not in MEDIA | {
                CHAT,
                RESPONSES,
                VOICE,
            }:
                continue
            try:
                if path in MEDIA:
                    if not pin:
                        continue
                    if doc is None:
                        doc = await document(assets, pin, row.get("openapi_url"))
                choice = operation(model, path, doc)
                choices[choice["label"]] = choice
            except (ValueError, KeyError, TypeError, httpx.HTTPError):
                continue
    return choices


def payload(choice, values):
    fields = {f["name"]: f for f in choice["fields"]}
    if not isinstance(values, dict) or set(values) - fields.keys():
        raise ValueError("Unknown form fields")
    result = dict(choice["constants"])
    for name, value in values.items():
        if value is not None and value != "":
            result[name] = _coerce(value, fields[name])
    if choice["media"] == "multipart/form-data":
        result["file" if choice["path"] == TRANSCRIBE else "image"] = "upload"
    if not Draft202012Validator(choice["schema"]).is_valid(result):
        raise ValueError("Check required fields and value ranges")
    return result
