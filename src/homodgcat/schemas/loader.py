from collections.abc import Mapping
from pathlib import Path
from typing import overload

import msgspec

from homodgcat.core.version import Version, beta_series_label, parse_version
from homodgcat.schemas.models import FieldMapping, SchemaError

_FIELD_MAPPING_DECODER = msgspec.json.Decoder(FieldMapping)
_FIELD_MAPPING_ENCODER = msgspec.json.Encoder()


def mapping_version_label(version: Version | str) -> str:
    ver = parse_version(version) if isinstance(version, str) else version
    return beta_series_label(ver) if ver.channel == "BETA" else ver.label


def mapping_filename_for_version(version: Version | str) -> str:
    return f"field_mappings_{mapping_version_label(version)}.json"


def load_field_mapping(path: str | Path) -> FieldMapping:
    file_path = Path(path)
    try:
        return _FIELD_MAPPING_DECODER.decode(file_path.read_bytes())
    except OSError as exc:
        raise SchemaError(f"Failed to read Field Mapping file {file_path}: {exc}") from exc
    except (msgspec.ValidationError, msgspec.DecodeError) as exc:
        raise SchemaError(f"Invalid Field Mapping JSON in {file_path}: {exc}") from exc


def save_field_mapping(mapping: FieldMapping, path: str | Path) -> Path:
    file_path = Path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(
        msgspec.json.format(_FIELD_MAPPING_ENCODER.encode(mapping), indent=2) + b"\n"
    )
    return file_path


def load_mapping_for_version(schemas_dir: str | Path, version: Version | str) -> FieldMapping:
    directory = Path(schemas_dir)
    ver = parse_version(version) if isinstance(version, str) else version
    names = [f"field_mappings_{ver.label}.json"]
    if ver.channel == "BETA":
        names.append(f"field_mappings_{beta_series_label(ver)}.json")
    for name in names:
        if (candidate := directory / name).is_file():
            return load_field_mapping(candidate)
    checked = " and ".join(names) if len(names) > 1 else f"expected {names[0]}"
    raise FileNotFoundError(
        f"No Field Mapping found for {ver.channel} version {ver.label!r} in {directory}: {checked}"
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
    candidate_keys: list[int | str] = [version.code, version.label]
    if version.channel == "BETA":
        candidate_keys.append(beta_series_label(version))
    for candidate in candidate_keys:
        for key, mapping in schemas.items():
            if key == candidate:
                return mapping
    raise KeyError(f"No FieldMapping provided for snapshot {version.label} ({version.code})")
