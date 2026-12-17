import re
from pathlib import Path

import msgspec

from homodgcat.config import models as config_models
from homodgcat.core.codec import staging_path
from homodgcat.core.types import Channel
from homodgcat.core.version import Version, parse_version

_REGISTRY_DECODER = msgspec.json.Decoder(dict[str, config_models.RegistryEntry])
_LOCAL_SOURCES_DECODER = msgspec.json.Decoder(dict[str, str | None])
_SUBSTITUTIONS_DECODER = msgspec.json.Decoder(config_models.SubstitutionTable)
_MANIFEST_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def _load_json[T](path: Path, decoder: msgspec.json.Decoder[T], label: str) -> T:
    try:
        return decoder.decode(path.read_bytes())
    except (OSError, msgspec.ValidationError, msgspec.DecodeError) as exc:
        raise config_models.ConfigError(f"Failed to load {label} {path}: {exc}") from exc


def _parse_version(source_id: str, raw: str, channel: Channel) -> Version:
    try:
        return parse_version(raw, channel=channel)
    except ValueError as exc:
        raise config_models.ConfigError(
            f"Source {source_id!r}: invalid version {raw!r}: {exc}"
        ) from exc


def load_registry(
    path: str | Path = config_models.DEFAULT_REGISTRY_PATH,
) -> config_models.SourceRegistry:
    registry_path = Path(path).expanduser()
    raw_entries = _load_json(registry_path, _REGISTRY_DECODER, "source registry")
    if not raw_entries:
        raise config_models.ConfigError(f"Source registry {registry_path} must not be empty")
    entries: dict[str, config_models.RegistrySource] = {}
    buckets: dict[str, dict[Version, str]] = {"rel": {}, "beta": {}, "readable": {}}
    required_channels = {
        config_models.REL_CURRENT_SOURCE_ID: "REL",
        config_models.BETA_READABLE_SOURCE_ID: "BETA",
    }
    for source_id, raw in raw_entries.items():
        if not source_id or source_id != source_id.strip():
            raise config_models.ConfigError(f"Invalid source id {source_id!r} in {registry_path}")
        if (required_channel := required_channels.get(source_id)) and (
            raw.channel != required_channel
        ):
            raise config_models.ConfigError(
                f"Source {source_id!r} in {registry_path} must use channel={required_channel!r}"
            )
        if isinstance(raw, config_models.DirectoryRegistryEntry):
            version = _parse_version(source_id, raw.version, raw.channel)
            entry = config_models.RegistrySource(
                id=source_id, kind="directory", channel=raw.channel, version=version
            )
            versions: tuple[Version, ...] = (version,)
        else:
            if raw.channel == "REL" and not raw.commits:
                raise config_models.ConfigError(
                    f"Source {source_id!r}: REL git commits map must not be empty"
                )
            pairs = (
                (_parse_version(source_id, ver_label, raw.channel), sha)
                for ver_label, sha in raw.commits.items()
            )
            commits = dict(sorted(pairs, key=lambda item: item[0].code))
            entry = config_models.RegistrySource(
                id=source_id, kind="git", channel=raw.channel, commits=commits
            )
            versions = tuple(commits)
        bucket_key = (
            "rel"
            if entry.channel == "REL"
            else "readable"
            if source_id == config_models.BETA_READABLE_SOURCE_ID
            else "beta"
        )
        bucket = buckets[bucket_key]
        for version in versions:
            if version in bucket:
                raise config_models.ConfigError(
                    f"Duplicate canonical version {version.label!r}: "
                    f"in {bucket[version]!r} and {source_id!r}"
                )
            bucket[version] = source_id
        entries[source_id] = entry
    if not buckets["rel"]:
        raise config_models.ConfigError(
            f"Source registry {registry_path} must define at least one REL source"
        )
    latest_rel = max(buckets["rel"])
    for key in ("beta", "readable"):
        for version, source_id in sorted(buckets[key].items()):
            if version.code <= latest_rel.code:
                raise config_models.ConfigError(
                    f"Retired BETA {version.label!r} in {source_id!r} "
                    f"(latest REL {latest_rel.label!r})"
                )
            if key == "readable" and version not in buckets["beta"]:
                raise config_models.ConfigError(
                    f"Orphan {config_models.BETA_READABLE_SOURCE_ID!r} version {version.label!r}"
                )
    return config_models.SourceRegistry(entries=entries)


def load_local_sources(
    path: str | Path = config_models.DEFAULT_SOURCES_PATH,
) -> dict[str, Path | None]:
    sources_path = Path(path).expanduser().resolve()
    resolved: dict[str, Path | None] = {}
    for source_id, raw in _load_json(
        sources_path, _LOCAL_SOURCES_DECODER, "local sources config"
    ).items():
        if raw is None:
            resolved[source_id] = None
            continue
        if not (cleaned := raw.strip()):
            raise config_models.ConfigError(
                f"Source {source_id!r} in {sources_path}: path must be non-empty or null"
            )
        candidate = Path(cleaned).expanduser()
        resolved[source_id] = (
            candidate if candidate.is_absolute() else (sources_path.parent / candidate).resolve()
        )
    return resolved


def load_sources_config(
    sources_path: str | Path = config_models.DEFAULT_SOURCES_PATH,
    *,
    registry_path: str | Path = config_models.DEFAULT_REGISTRY_PATH,
) -> tuple[config_models.ResolvedSourceConfig, ...]:
    registry = load_registry(registry_path)
    local_sources = load_local_sources(sources_path)
    if unknown := sorted(set(local_sources) - set(registry.entries)):
        raise config_models.ConfigError(
            f"Unknown source id(s) in {sources_path}: {', '.join(unknown)}"
        )
    active = {source_id: path for source_id, path in local_sources.items() if path is not None}
    if (
        config_models.REL_CURRENT_SOURCE_ID in registry.entries
        and config_models.REL_CURRENT_SOURCE_ID not in active
    ):
        raise config_models.ConfigError(
            f"Required source {config_models.REL_CURRENT_SOURCE_ID!r} missing from {sources_path}"
        )
    resolved = tuple(
        config_models.ResolvedSourceConfig(
            id=entry.id,
            path=active[source_id],
            kind=entry.kind,
            channel=entry.channel,
            version=entry.version,
            commits=entry.commits,
        )
        for source_id, entry in registry.entries.items()
        if source_id in active
    )
    if not any(source.channel == "REL" for source in resolved):
        raise config_models.ConfigError(
            f"At least one REL Data Source must be configured in {sources_path}"
        )
    if any(source.id == config_models.BETA_READABLE_SOURCE_ID for source in resolved) and not any(
        source.channel == "BETA" and source.id != config_models.BETA_READABLE_SOURCE_ID
        for source in resolved
    ):
        raise config_models.ConfigError(
            f"Source {config_models.BETA_READABLE_SOURCE_ID!r} requires a primary BETA source "
            f"in {sources_path}"
        )
    return resolved


def load_substitutions(
    path: str | Path = config_models.DEFAULT_SUBSTITUTIONS_PATH,
) -> config_models.SubstitutionTable:
    return _load_json(Path(path).expanduser(), _SUBSTITUTIONS_DECODER, "substitutions file")


def load_manifest_pin(
    path: str | Path = config_models.DEFAULT_MANIFEST_PIN_PATH,
) -> str:
    pin_path = Path(path).expanduser()
    try:
        raw = pin_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise config_models.ConfigError(f"Failed to load manifest pin {pin_path}: {exc}") from exc
    cleaned = raw.strip()
    if _MANIFEST_SHA256_RE.fullmatch(cleaned) is None:
        raise config_models.ConfigError(
            f"Invalid manifest pin in {pin_path}: expected 64 hex characters, got {cleaned!r}"
        )
    return cleaned.lower()


def write_manifest_pin(
    digest: str,
    path: str | Path = config_models.DEFAULT_MANIFEST_PIN_PATH,
) -> Path:
    cleaned = digest.strip()
    if _MANIFEST_SHA256_RE.fullmatch(cleaned) is None:
        raise config_models.ConfigError(
            f"Invalid manifest pin digest: expected 64 hex characters, got {digest!r}"
        )
    normalized = cleaned.lower()
    pin_path = Path(path).expanduser()
    pin_path.parent.mkdir(parents=True, exist_ok=True)
    staged = staging_path(pin_path, "pin")
    try:
        staged.write_text(f"{normalized}\n", encoding="utf-8")
        staged.replace(pin_path)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
    return pin_path
