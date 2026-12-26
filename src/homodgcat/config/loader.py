import re
from collections.abc import Mapping
from pathlib import Path

import msgspec

from homodgcat.config import models as cm
from homodgcat.core.codec import atomic_write_bytes
from homodgcat.core.types import Channel
from homodgcat.core.version import Version, parse_version

_REGISTRY_DECODER = msgspec.json.Decoder(dict[str, cm.RegistryEntry])
_LOCAL_SOURCES_DECODER = msgspec.json.Decoder(dict[str, str | None])
_SUBSTITUTIONS_DECODER = msgspec.json.Decoder(cm.SubstitutionTable)
_MANIFEST_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_REQUIRED_CHANNELS: dict[str, Channel] = {
    cm.REL_CURRENT_SOURCE_ID: "REL",
    cm.BETA_READABLE_SOURCE_ID: "BETA",
}


def _load_json[T](path: Path, decoder: msgspec.json.Decoder[T], label: str) -> T:
    try:
        return decoder.decode(path.read_bytes())
    except (OSError, msgspec.ValidationError, msgspec.DecodeError) as exc:
        raise cm.ConfigError(f"Failed to load {label} {path}: {exc}") from exc


def _parse_version(source_id: str, raw: str, channel: Channel) -> Version:
    try:
        return parse_version(raw, channel=channel)
    except ValueError as exc:
        raise cm.ConfigError(f"Source {source_id!r}: invalid version {raw!r}: {exc}") from exc


def _normalize_pin(raw: str, label: str) -> str:
    cleaned = raw.strip()
    if _MANIFEST_SHA256_RE.fullmatch(cleaned) is None:
        raise cm.ConfigError(f"Invalid {label}: expected 64 hex characters, got {cleaned!r}")
    return cleaned.lower()


def validate_beta_versions(
    latest_rel: Version,
    beta_sources: Mapping[Version, str],
    readable_sources: Mapping[Version, str],
    error_cls: type[Exception] = cm.ConfigError,
) -> None:
    for is_supp, bucket in ((False, beta_sources), (True, readable_sources)):
        for ver, sid in sorted(bucket.items()):
            if ver.code <= latest_rel.code:
                raise error_cls(
                    f"Retired BETA {ver.label!r} in {sid!r} (latest REL {latest_rel.label!r})"
                )
            if is_supp and ver not in beta_sources:
                raise error_cls(f"Orphan {cm.BETA_READABLE_SOURCE_ID!r} version {ver.label!r}")


def load_registry(path: str | Path = cm.DEFAULT_REGISTRY_PATH) -> cm.SourceRegistry:
    registry_path = Path(path).expanduser()
    raw_entries = _load_json(registry_path, _REGISTRY_DECODER, "source registry")
    if not raw_entries:
        raise cm.ConfigError(f"Source registry {registry_path} must not be empty")
    entries: dict[str, cm.RegistrySource] = {}
    buckets: dict[str, dict[Version, str]] = {"rel": {}, "beta": {}, "readable": {}}
    for sid, raw in raw_entries.items():
        if not sid or sid != sid.strip():
            raise cm.ConfigError(f"Invalid source id {sid!r} in {registry_path}")
        if (req_ch := _REQUIRED_CHANNELS.get(sid)) and raw.channel != req_ch:
            raise cm.ConfigError(f"Source {sid!r} in {registry_path} must use channel={req_ch!r}")
        if isinstance(raw, cm.DirectoryRegistryEntry):
            ver = _parse_version(sid, raw.version, raw.channel)
            entry = cm.RegistrySource(id=sid, kind="directory", channel=raw.channel, version=ver)
            versions: tuple[Version, ...] = (ver,)
        else:
            if raw.channel == "REL" and not raw.commits:
                raise cm.ConfigError(f"Source {sid!r}: REL git commits map must not be empty")
            commits = dict(
                sorted(
                    ((_parse_version(sid, v, raw.channel), s) for v, s in raw.commits.items()),
                    key=lambda item: item[0].code,
                )
            )
            entry = cm.RegistrySource(id=sid, kind="git", channel=raw.channel, commits=commits)
            versions = tuple(commits)
        bucket = buckets[
            "rel"
            if entry.channel == "REL"
            else "readable"
            if sid == cm.BETA_READABLE_SOURCE_ID
            else "beta"
        ]
        for ver in versions:
            if ver in bucket:
                raise cm.ConfigError(
                    f"Duplicate canonical version {ver.label!r}: in {bucket[ver]!r} and {sid!r}"
                )
            bucket[ver] = sid
        entries[sid] = entry
    if not buckets["rel"]:
        raise cm.ConfigError(f"Source registry {registry_path} must define at least one REL source")
    validate_beta_versions(max(buckets["rel"]), buckets["beta"], buckets["readable"])
    return cm.SourceRegistry(entries=entries)


def load_local_sources(path: str | Path = cm.DEFAULT_SOURCES_PATH) -> dict[str, Path | None]:
    sources_path = Path(path).expanduser().resolve()
    resolved: dict[str, Path | None] = {}
    for sid, raw in _load_json(
        sources_path, _LOCAL_SOURCES_DECODER, "local sources config"
    ).items():
        if raw is None:
            resolved[sid] = None
            continue
        if not (cleaned := raw.strip()):
            raise cm.ConfigError(
                f"Source {sid!r} in {sources_path}: path must be non-empty or null"
            )
        cand = Path(cleaned).expanduser()
        resolved[sid] = cand if cand.is_absolute() else (sources_path.parent / cand).resolve()
    return resolved


def load_sources_config(
    sources_path: str | Path = cm.DEFAULT_SOURCES_PATH,
    *,
    registry_path: str | Path = cm.DEFAULT_REGISTRY_PATH,
) -> tuple[cm.ResolvedSourceConfig, ...]:
    registry = load_registry(registry_path)
    local_sources = load_local_sources(sources_path)
    if unknown := sorted(set(local_sources) - set(registry.entries)):
        raise cm.ConfigError(f"Unknown source id(s) in {sources_path}: {', '.join(unknown)}")
    active = {sid: p for sid, p in local_sources.items() if p is not None}
    if cm.REL_CURRENT_SOURCE_ID in registry.entries and cm.REL_CURRENT_SOURCE_ID not in active:
        raise cm.ConfigError(
            f"Required source {cm.REL_CURRENT_SOURCE_ID!r} missing from {sources_path}"
        )
    resolved = tuple(
        cm.ResolvedSourceConfig(
            id=e.id,
            path=active[sid],
            kind=e.kind,
            channel=e.channel,
            version=e.version,
            commits=e.commits,
        )
        for sid, e in registry.entries.items()
        if sid in active
    )
    if not any(s.channel == "REL" for s in resolved):
        raise cm.ConfigError(f"At least one REL Data Source must be configured in {sources_path}")
    if any(s.id == cm.BETA_READABLE_SOURCE_ID for s in resolved) and not any(
        s.channel == "BETA" and s.id != cm.BETA_READABLE_SOURCE_ID for s in resolved
    ):
        raise cm.ConfigError(
            f"Source {cm.BETA_READABLE_SOURCE_ID!r} requires a primary BETA source "
            f"in {sources_path}"
        )
    return resolved


def load_substitutions(path: str | Path = cm.DEFAULT_SUBSTITUTIONS_PATH) -> cm.SubstitutionTable:
    return _load_json(Path(path).expanduser(), _SUBSTITUTIONS_DECODER, "substitutions file")


def load_manifest_pin(path: str | Path = cm.DEFAULT_MANIFEST_PIN_PATH) -> str:
    pin_path = Path(path).expanduser()
    try:
        raw = pin_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise cm.ConfigError(f"Failed to load manifest pin {pin_path}: {exc}") from exc
    return _normalize_pin(raw, f"manifest pin in {pin_path}")


def write_manifest_pin(digest: str, path: str | Path = cm.DEFAULT_MANIFEST_PIN_PATH) -> Path:
    normalized = _normalize_pin(digest, "manifest pin digest")
    return atomic_write_bytes(Path(path).expanduser(), f"{normalized}\n".encode(), tag="pin")
