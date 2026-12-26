from collections.abc import Mapping
from pathlib import Path

import msgspec

from homodgcat.config import models as cm
from homodgcat.core.codec import atomic_write_bytes, normalize_sha256_hex
from homodgcat.core.types import Channel
from homodgcat.core.version import Version, parse_version

_REQ_CH: dict[str, Channel] = {cm.REL_CURRENT_SOURCE_ID: "REL", cm.BETA_READABLE_SOURCE_ID: "BETA"}


def _load_json[T](path: Path, target: type[T], label: str) -> T:
    try:
        return msgspec.json.decode(path.read_bytes(), type=target)
    except (OSError, msgspec.ValidationError, msgspec.DecodeError) as exc:
        raise cm.ConfigError(f"Failed to load {label} {path}: {exc}") from exc


def _parse_ver(sid: str, raw: str, ch: Channel) -> Version:
    try:
        return parse_version(raw, channel=ch)
    except ValueError as exc:
        raise cm.ConfigError(f"Source {sid!r}: invalid version {raw!r}: {exc}") from exc


def validate_beta_versions(
    latest_rel: Version,
    beta_sources: Mapping[Version, str],
    readable_sources: Mapping[Version, str],
    error_cls: type[Exception] = cm.ConfigError,
) -> None:
    for is_supp, bkt in ((False, beta_sources), (True, readable_sources)):
        for ver, sid in sorted(bkt.items()):
            if ver.code <= latest_rel.code:
                msg = f"Retired BETA {ver.label!r} in {sid!r} (latest REL {latest_rel.label!r})"
                raise error_cls(msg)
            if is_supp and ver not in beta_sources:
                raise error_cls(f"Orphan {cm.BETA_READABLE_SOURCE_ID!r} version {ver.label!r}")


def load_registry(path: str | Path = cm.DEFAULT_REGISTRY_PATH) -> cm.SourceRegistry:
    reg_p = Path(path).expanduser()
    if not (raw_entries := _load_json(reg_p, dict[str, cm.RegistryEntry], "source registry")):
        raise cm.ConfigError(f"Source registry {reg_p} must not be empty")
    entries: dict[str, cm.RegistrySource] = {}
    buckets: dict[str, dict[Version, str]] = {"rel": {}, "beta": {}, "readable": {}}
    br_id, rs = cm.BETA_READABLE_SOURCE_ID, cm.RegistrySource
    for sid, raw in raw_entries.items():
        if not sid or sid != sid.strip():
            raise cm.ConfigError(f"Invalid source id {sid!r} in {reg_p}")
        ch = raw.channel
        if (req := _REQ_CH.get(sid)) and ch != req:
            raise cm.ConfigError(f"Source {sid!r} in {reg_p} must use channel={req!r}")
        if isinstance(raw, cm.DirectoryRegistryEntry):
            ver = _parse_ver(sid, raw.version, ch)
            entry, vers = rs(id=sid, kind="directory", channel=ch, version=ver), (ver,)
        else:
            if ch == "REL" and not raw.commits:
                raise cm.ConfigError(f"Source {sid!r}: REL git commits map must not be empty")
            cmts = dict(sorted((_parse_ver(sid, v, ch), s) for v, s in raw.commits.items()))
            entry, vers = rs(id=sid, kind="git", channel=ch, commits=cmts), tuple(cmts)
        bkt = buckets["rel" if ch == "REL" else ("readable" if sid == br_id else "beta")]
        for ver in vers:
            if ver in bkt:
                msg = f"Duplicate canonical version {ver.label!r}: in {bkt[ver]!r} and {sid!r}"
                raise cm.ConfigError(msg)
            bkt[ver] = sid
        entries[sid] = entry
    if not buckets["rel"]:
        raise cm.ConfigError(f"Source registry {reg_p} must define at least one REL source")
    validate_beta_versions(max(buckets["rel"]), buckets["beta"], buckets["readable"])
    return cm.SourceRegistry(entries=entries)


def load_local_sources(path: str | Path = cm.DEFAULT_SOURCES_PATH) -> dict[str, Path | None]:
    src_p = Path(path).expanduser().resolve()
    out: dict[str, Path | None] = {}
    for sid, raw in _load_json(src_p, dict[str, str | None], "local sources config").items():
        if raw is not None and not (raw := raw.strip()):
            raise cm.ConfigError(f"Source {sid!r} in {src_p}: path must be non-empty or null")
        c = None if raw is None else Path(raw).expanduser()
        out[sid] = None if c is None else (c if c.is_absolute() else (src_p.parent / c).resolve())
    return out


def load_sources_config(
    sources_path: str | Path = cm.DEFAULT_SOURCES_PATH,
    *,
    registry_path: str | Path = cm.DEFAULT_REGISTRY_PATH,
) -> tuple[cm.ResolvedSourceConfig, ...]:
    reg, local = load_registry(registry_path), load_local_sources(sources_path)
    if unknown := sorted(set(local) - set(reg.entries)):
        raise cm.ConfigError(f"Unknown source id(s) in {sources_path}: {', '.join(unknown)}")
    active = {sid: p for sid, p in local.items() if p is not None}
    rc_id, br_id, rc = cm.REL_CURRENT_SOURCE_ID, cm.BETA_READABLE_SOURCE_ID, cm.ResolvedSourceConfig
    if rc_id in reg.entries and rc_id not in active:
        raise cm.ConfigError(f"Required source {rc_id!r} missing from {sources_path}")
    resolved = tuple(
        rc(
            id=e.id,
            path=active[s],
            kind=e.kind,
            channel=e.channel,
            version=e.version,
            commits=e.commits,
        )
        for s, e in reg.entries.items()
        if s in active
    )
    if not any(s.channel == "REL" for s in resolved):
        raise cm.ConfigError(f"At least one REL Data Source must be configured in {sources_path}")
    if br_id in active and not any(s.channel == "BETA" and s.id != br_id for s in resolved):
        raise cm.ConfigError(f"Source {br_id!r} requires a primary BETA source in {sources_path}")
    return resolved


def load_substitutions(path: str | Path = cm.DEFAULT_SUBSTITUTIONS_PATH) -> cm.SubstitutionTable:
    return _load_json(Path(path).expanduser(), cm.SubstitutionTable, "substitutions file")


def load_manifest_pin(path: str | Path = cm.DEFAULT_MANIFEST_PIN_PATH) -> str:
    p = Path(path).expanduser()
    try:
        raw = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise cm.ConfigError(f"Failed to load manifest pin {p}: {exc}") from exc
    return normalize_sha256_hex(raw, label=f"manifest pin in {p}", error_cls=cm.ConfigError)


def write_manifest_pin(digest: str, path: str | Path = cm.DEFAULT_MANIFEST_PIN_PATH) -> Path:
    norm = normalize_sha256_hex(digest, label="manifest pin digest", error_cls=cm.ConfigError)
    return atomic_write_bytes(Path(path).expanduser(), f"{norm}\n".encode(), tag="pin")
