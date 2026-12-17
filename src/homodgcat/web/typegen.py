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
_REF_PREFIX = "#/$defs/"


def _format_prop_key(name: str) -> str:
    return name if _IDENT_RE.match(name) else json.dumps(name)


def _needs_array_parens(ts_type: str) -> bool:
    return " | " in ts_type or " & " in ts_type or "\n" in ts_type


def _dedupe_preserve_order(items: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _as_schema(value: object) -> JsonSchema:
    if isinstance(value, dict):
        return {str(k): v for k, v in value.items()}
    raise TypeError(f"Expected JSON schema object, got {type(value).__name__}")


def _render_object_body(schema: JsonSchema, indent: int) -> str:
    raw_props = schema.get("properties")
    props = _as_schema(raw_props) if isinstance(raw_props, dict) else {}
    raw_required = schema.get("required")
    required: set[str] = (
        {str(item) for item in raw_required} if isinstance(raw_required, list) else set()
    )
    if not props:
        return "{}"
    pad = " " * (indent + 2)
    closing = " " * indent
    lines = ["{"]
    for key, raw_prop_schema in props.items():
        opt = "" if key in required else "?"
        rendered = _render_schema(_as_schema(raw_prop_schema), indent + 2)
        lines.append(f"{pad}{_format_prop_key(key)}{opt}: {rendered};")
    lines.append(f"{closing}}}")
    return "\n".join(lines)


def _render_primitive_type(type_name: str, schema: JsonSchema, indent: int) -> str:
    if type_name == "null":
        return "null"
    if type_name == "boolean":
        return "boolean"
    if type_name in {"integer", "number"}:
        return "number"
    if type_name == "string":
        return "string"
    if type_name == "array":
        prefix_items = schema.get("prefixItems")
        if isinstance(prefix_items, list):
            rendered_tuple = [_render_schema(_as_schema(item), indent) for item in prefix_items]
            return f"[{', '.join(rendered_tuple)}]"
        raw_items = schema.get("items")
        item_ts = (
            _render_schema(_as_schema(raw_items), indent) if raw_items is not None else "unknown"
        )
        return f"({item_ts})[]" if _needs_array_parens(item_ts) else f"{item_ts}[]"
    if type_name == "object":
        raw_props = schema.get("properties")
        raw_additional = schema.get("additionalProperties")
        has_props = isinstance(raw_props, dict) and len(raw_props) > 0
        if isinstance(raw_additional, dict):
            val_ts = _render_schema(_as_schema(raw_additional), indent)
            record_ts = f"Record<string, {val_ts}>"
            return (
                f"{_render_object_body(schema, indent)} & {record_ts}" if has_props else record_ts
            )
        if has_props:
            return _render_object_body(schema, indent)
        if raw_additional is False:
            return "Record<string, never>"
        return "Record<string, unknown>"
    raise ValueError(f"Unsupported JSON schema type: {type_name!r}")


def _render_schema(schema: JsonSchema, indent: int = 0) -> str:
    ref = schema.get("$ref")
    if isinstance(ref, str):
        if not ref.startswith(_REF_PREFIX):
            raise ValueError(f"Unsupported JSON schema $ref: {ref!r}")
        return ref.removeprefix(_REF_PREFIX)

    if "const" in schema:
        return json.dumps(schema["const"])

    enum_values = schema.get("enum")
    if isinstance(enum_values, list):
        return " | ".join(json.dumps(val) for val in enum_values)

    for union_key in ("anyOf", "oneOf"):
        variants = schema.get(union_key)
        if isinstance(variants, list):
            rendered = _dedupe_preserve_order(
                [_render_schema(_as_schema(variant), indent) for variant in variants]
            )
            return " | ".join(rendered)

    all_of = schema.get("allOf")
    if isinstance(all_of, list):
        rendered = _dedupe_preserve_order(
            [_render_schema(_as_schema(part), indent) for part in all_of]
        )
        return " & ".join(rendered)

    raw_type = schema.get("type")
    if isinstance(raw_type, str):
        return _render_primitive_type(raw_type, schema, indent)
    if isinstance(raw_type, list):
        rendered = _dedupe_preserve_order(
            [_render_primitive_type(str(t), schema, indent) for t in raw_type]
        )
        return " | ".join(rendered)

    return "unknown"


def render_typescript_types(exported_types: Sequence[object]) -> str:
    _, raw_components = msgspec.json.schema_components(exported_types)
    blocks: list[str] = []
    for name in sorted(raw_components):
        schema = _as_schema(raw_components[name])
        raw_props = schema.get("properties")
        is_plain_object = (
            schema.get("type") == "object"
            and isinstance(raw_props, dict)
            and len(raw_props) > 0
            and not isinstance(schema.get("additionalProperties"), dict)
        )
        if is_plain_object:
            body = _render_object_body(schema, indent=0)
            blocks.append(f"export interface {name} {body}")
        else:
            ts_type = _render_schema(schema, indent=0)
            blocks.append(f"export type {name} = {ts_type};")
    return "\n\n".join(blocks) + "\n"


def default_types_output_path(project_root: Path | None = None) -> Path:
    if project_root is None:
        if env_web_root := os.getenv("HOMODGCAT_WEB_ROOT"):
            return Path(env_web_root).resolve() / "src" / "generated" / "types.ts"
        return default_project_root() / "web" / "src" / "generated" / "types.ts"
    return project_root / "web" / "src" / "generated" / "types.ts"


def sync_typescript_types(
    output_path: Path | None = None,
    exported_types: Sequence[object] = WEB_EXPORTED_TYPES,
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


def write_typescript_types(
    output_path: Path | None = None,
    exported_types: Sequence[object] = WEB_EXPORTED_TYPES,
) -> Path:
    target, _ = sync_typescript_types(output_path=output_path, exported_types=exported_types)
    return target


if __name__ == "__main__":
    if os.getenv("HOMODGCAT_SKIP_TYPEGEN") != "1":
        sync_typescript_types()
