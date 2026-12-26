from __future__ import annotations

import json
import os
import re
from collections.abc import Sequence
from pathlib import Path

import msgspec

from homodgcat.core.codec import staging_path
from homodgcat.web.models import WEB_EXPORTED_TYPES
from homodgcat.web.settings import default_project_root

type JsonSchema = dict[str, object]

_IDENT_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")
_PRIMITIVES = {
    "null": "null",
    "boolean": "boolean",
    "integer": "number",
    "number": "number",
    "string": "string",
}


def _as_schema(value: object) -> JsonSchema:
    if isinstance(value, dict):
        return {str(k): v for k, v in value.items()}
    raise TypeError(f"Expected JSON schema object, got {type(value).__name__}")


def _render_object_body(schema: JsonSchema, indent: int) -> str:
    raw_props = schema.get("properties")
    if not isinstance(raw_props, dict) or not raw_props:
        return "{}"
    raw_req = schema.get("required")
    req = {str(i) for i in raw_req} if isinstance(raw_req, list) else set()
    pad = " " * (indent + 2)
    rows = [
        f"{pad}{k if _IDENT_RE.match(k) else json.dumps(k)}{'' if k in req else '?'}: "
        f"{_render_schema(_as_schema(v), indent + 2)};"
        for k, v in _as_schema(raw_props).items()
    ]
    return "\n".join(["{", *rows, f"{' ' * indent}}}"])


def _render_primitive_type(type_name: str, schema: JsonSchema, indent: int) -> str:
    if (prim := _PRIMITIVES.get(type_name)) is not None:
        return prim
    if type_name == "array":
        if isinstance(prefix := schema.get("prefixItems"), list):
            return f"[{', '.join(_render_schema(_as_schema(i), indent) for i in prefix)}]"
        raw = schema.get("items")
        ts = _render_schema(_as_schema(raw), indent) if raw is not None else "unknown"
        return f"({ts})[]" if any(s in ts for s in (" | ", " & ", "\n")) else f"{ts}[]"
    if type_name == "object":
        raw_props, raw_add = schema.get("properties"), schema.get("additionalProperties")
        has_props = isinstance(raw_props, dict) and bool(raw_props)
        if isinstance(raw_add, dict):
            rec = f"Record<string, {_render_schema(_as_schema(raw_add), indent)}>"
            return f"{_render_object_body(schema, indent)} & {rec}" if has_props else rec
        if has_props:
            return _render_object_body(schema, indent)
        return "Record<string, never>" if raw_add is False else "Record<string, unknown>"
    raise ValueError(f"Unsupported JSON schema type: {type_name!r}")


def _render_schema(schema: JsonSchema, indent: int = 0) -> str:
    if isinstance(ref := schema.get("$ref"), str):
        if not ref.startswith("#/$defs/"):
            raise ValueError(f"Unsupported JSON schema $ref: {ref!r}")
        return ref.removeprefix("#/$defs/")
    if "const" in schema:
        return json.dumps(schema["const"])
    if isinstance(enum_vals := schema.get("enum"), list):
        return " | ".join(json.dumps(v) for v in enum_vals)
    for key, sep in (("anyOf", " | "), ("oneOf", " | "), ("allOf", " & ")):
        if isinstance(parts := schema.get(key), list):
            return sep.join(dict.fromkeys(_render_schema(_as_schema(p), indent) for p in parts))
    raw_type = schema.get("type")
    if isinstance(raw_type, str):
        return _render_primitive_type(raw_type, schema, indent)
    if isinstance(raw_type, list):
        return " | ".join(
            dict.fromkeys(_render_primitive_type(str(t), schema, indent) for t in raw_type)
        )
    return "unknown"


def render_typescript_types(exported_types: Sequence[object]) -> str:
    _, raw_components = msgspec.json.schema_components(exported_types)
    blocks: list[str] = []
    for name in sorted(raw_components):
        schema = _as_schema(raw_components[name])
        raw_props = schema.get("properties")
        is_iface = (
            schema.get("type") == "object"
            and isinstance(raw_props, dict)
            and bool(raw_props)
            and not isinstance(schema.get("additionalProperties"), dict)
        )
        blocks.append(
            f"export interface {name} {_render_object_body(schema, 0)}"
            if is_iface
            else f"export type {name} = {_render_schema(schema, 0)};"
        )
    return "\n\n".join(blocks) + "\n"


def default_types_output_path(project_root: Path | None = None) -> Path:
    if project_root is None and (env_web := os.getenv("HOMODGCAT_WEB_ROOT")):
        web_root = Path(env_web).resolve()
    else:
        web_root = (default_project_root() if project_root is None else project_root) / "web"
    return web_root / "src" / "generated" / "types.ts"


def sync_typescript_types(
    output_path: Path | None = None, exported_types: Sequence[object] = WEB_EXPORTED_TYPES
) -> tuple[Path, bool]:
    target = default_types_output_path() if output_path is None else output_path
    rendered = render_typescript_types(exported_types).encode("utf-8")
    if target.is_file():
        try:
            if target.read_bytes() == rendered:
                return target, False
        except OSError:
            pass
    target.parent.mkdir(parents=True, exist_ok=True)
    staged = staging_path(target, "types")
    try:
        staged.write_bytes(rendered)
        staged.replace(target)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
    return target, True


if __name__ == "__main__":
    if os.getenv("HOMODGCAT_SKIP_TYPEGEN") != "1":
        sync_typescript_types()
