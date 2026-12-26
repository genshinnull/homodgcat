from collections.abc import Mapping
from pathlib import Path
from typing import overload

import msgspec

from homodgcat.core.version import Version, beta_series_label, parse_version
from homodgcat.schemas.models import FieldMapping, SchemaError

_DECODER, _ENCODER = msgspec.json.Decoder(FieldMapping), msgspec.json.Encoder()


def mapping_version_label(version: Version | str) -> str:
    ver = parse_version(version) if isinstance(version, str) else version
    return beta_series_label(ver) if ver.channel == "BETA" else ver.label


def mapping_filename_for_version(version: Version | str) -> str:
    return f"field_mappings_{mapping_version_label(version)}.json"


def load_field_mapping(path: str | Path) -> FieldMapping:
    fp = Path(path)
    try:
        return _DECODER.decode(fp.read_bytes())
    except (OSError, msgspec.ValidationError, msgspec.DecodeError) as exc:
        raise SchemaError(f"Failed to load Field Mapping {fp}: {exc}") from exc


def save_field_mapping(mapping: FieldMapping, path: str | Path) -> Path:
    fp = Path(path)
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_bytes(msgspec.json.format(_ENCODER.encode(mapping), indent=2) + b"\n")
    return fp


def load_mapping_for_version(schemas_dir: str | Path, version: Version | str) -> FieldMapping:
    ver = parse_version(version) if isinstance(version, str) else version
    name = mapping_filename_for_version(ver)
    if (candidate := Path(schemas_dir) / name).is_file():
        return load_field_mapping(candidate)
    raise FileNotFoundError(
        f"No Field Mapping found for {ver.channel} {ver.label!r} in {schemas_dir}: expected {name}"
    )


@overload
def resolve_field_mapping(schemas: str | Path, version: Version) -> FieldMapping: ...


@overload
def resolve_field_mapping[T](schemas: Mapping[int, T] | Mapping[str, T], version: Version) -> T: ...


@overload
def resolve_field_mapping[T](
    schemas: str | Path | Mapping[int, T] | Mapping[str, T], version: Version
) -> FieldMapping | T: ...


def resolve_field_mapping[T](
    schemas: str | Path | Mapping[int, T] | Mapping[str, T], version: Version
) -> FieldMapping | T:
    if isinstance(schemas, (str, Path)):
        return load_mapping_for_version(schemas, version)
    keys: tuple[int | str, ...] = (
        (version.code, version.label, beta_series_label(version))
        if version.channel == "BETA"
        else (version.code, version.label)
    )
    for cand in keys:
        for key, mapping in schemas.items():
            if key == cand:
                return mapping
    raise KeyError(f"No FieldMapping provided for snapshot {version.label} ({version.code})")
