"""Shared, local-only OpenAPI form utilities."""

import json

_MULTILINE = {"prompt", "lyrics", "negative_prompt", "text", "input", "messages"}


def _resolve(node, document, seen: tuple):
    if not isinstance(node, dict):
        return node
    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/"):
        if ref in seen:
            return {"type": "object"}
        target = document
        for part in ref[2:].split("/"):
            if not isinstance(target, dict):
                return {"type": "object"}
            target = target.get(part.replace("~1", "/").replace("~0", "~"))
        return _resolve(target, document, seen + (ref,))
    if isinstance(node.get("allOf"), list):
        merged = {"type": "object", "properties": {}, "required": []}
        for part in node["allOf"]:
            resolved = _resolve(part, document, seen)
            if not isinstance(resolved, dict):
                continue
            merged["properties"].update(resolved.get("properties") or {})
            merged["required"].extend(resolved.get("required") or [])
        return merged
    return node


def _fields(schema) -> list:
    if not isinstance(schema, dict):
        return []
    properties = schema.get("properties") or {}
    if not isinstance(properties, dict) or not properties:
        return []
    required = set(schema.get("required") or [])
    fields = []
    for name, spec in properties.items():
        if not isinstance(spec, dict):
            continue
        kind = spec.get("type")
        if isinstance(kind, list):
            kind = next(
                (item for item in kind if item != "null"), kind[0] if kind else "string"
            )
        if kind not in {"string", "integer", "number", "boolean"}:
            kind = "json"
        field = {"name": name, "type": kind, "required": name in required}
        if spec.get("description"):
            field["description"] = spec["description"]
        if "default" in spec:
            field["default"] = spec["default"]
        if isinstance(spec.get("enum"), list):
            field["enum"] = spec["enum"]
        for bound in ("minimum", "maximum"):
            if isinstance(spec.get(bound), int | float) and not isinstance(
                spec.get(bound), bool
            ):
                field[bound] = spec[bound]
        if kind == "string" and (
            name in _MULTILINE or (spec.get("maxLength") or 0) > 160
        ):
            field["multiline"] = True
        fields.append(field)
    return fields


def _coerce(value, spec: dict):
    kind = spec.get("type")
    if kind == "integer" and not isinstance(value, bool):
        return int(value)
    if kind == "number" and not isinstance(value, bool):
        return float(value)
    if kind == "boolean":
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes"}
        return bool(value)
    if kind == "json" and isinstance(value, str):
        text = value.strip()
        if not text:
            return value
        try:
            return json.loads(text)
        except ValueError:
            return value
    return value
