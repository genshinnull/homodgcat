from __future__ import annotations

import re

import msgspec

from homodgcat.core.types import Channel

_VERSION_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d?)(?:\.(5[0-9]))?$")


class Version(msgspec.Struct, kw_only=True, frozen=True, order=True, gc=False, cache_hash=True):
    code: int
    label: str
    channel: Channel


def parse_version(label: str, *, channel: Channel | None = None) -> Version:
    if not isinstance(label, str) or not (match := _VERSION_RE.match(label)):
        expected = "X.Y" if channel == "REL" else "X.Y.5N" if channel == "BETA" else "X.Y or X.Y.5N"
        raise ValueError(f"Invalid version string {label!r}: expected {expected}")
    patch_str = match.group(3)
    detected_channel: Channel = "BETA" if patch_str is not None else "REL"
    if channel is not None and channel != detected_channel:
        raise ValueError(f"Version {label!r} is {detected_channel}, expected channel {channel!r}")
    code = (
        int(match.group(1)) * 10000
        + int(match.group(2)) * 100
        + (int(patch_str) if patch_str else 0)
    )
    return Version(code=code, label=label, channel=detected_channel)


def encode_version(label: str, *, channel: Channel | None = None) -> int:
    return parse_version(label, channel=channel).code


def version_channel(code: int) -> Channel:
    if isinstance(code, bool) or not isinstance(code, int) or code < 0:
        raise ValueError(f"Invalid encoded version code: {code!r}")
    patch = code % 100
    if patch == 0:
        return "REL"
    if 50 <= patch <= 59:
        return "BETA"
    raise ValueError(f"Invalid encoded version code {code}: patch {patch} must be 0 or 50..59")


def format_version(code: int) -> str:
    channel = version_channel(code)
    major, minor, patch = code // 10000, (code % 10000) // 100, code % 100
    return f"{major}.{minor}" if channel == "REL" else f"{major}.{minor}.{patch}"


def beta_series_label(version: Version | str) -> str:
    parsed = parse_version(version, channel="BETA") if isinstance(version, str) else version
    if parsed.channel != "BETA":
        raise ValueError(f"Version {parsed.label!r} is not a BETA version")
    return f"{parsed.code // 10000}.{(parsed.code % 10000) // 100}.5x"
