from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

import msgspec

from homodgcat.bundle.manifest import normalize_sha256
from homodgcat.config.loader import load_manifest_pin
from homodgcat.config.models import DEFAULT_MANIFEST_PIN_PATH

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})


def _parse_bool_env(name: str, default: bool) -> bool:
    if (raw := os.getenv(name)) is None:
        return default
    if (norm := raw.strip().lower()) in _TRUE_VALUES:
        return True
    if norm in _FALSE_VALUES:
        return False
    raise ValueError(f"Invalid boolean environment variable {name}={raw!r}")


def _parse_int_env(name: str, default: int, lo: int = 0, hi: int | None = None) -> int:
    if (raw := os.getenv(name)) is None:
        return default
    try:
        val = int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"Invalid integer environment variable {name}={raw!r}") from exc
    if val < lo:
        raise ValueError(f"Environment variable {name} must be >= {lo}, got {val}")
    if hi is not None and val > hi:
        raise ValueError(f"Environment variable {name} must be <= {hi}, got {val}")
    return val


def default_project_root() -> Path:
    cwd = Path.cwd()
    if (cwd / "web").is_dir():
        return cwd
    candidate = Path(__file__).resolve().parents[3]
    return candidate if (candidate / "web").is_dir() else cwd


def resolve_manifest_pin(
    project_root: Path,
    *,
    explicit_sha256: str | None = None,
    require_pin: bool = False,
    allow_unpinned: bool = False,
    pin_path: Path | None = None,
) -> str | None:
    if allow_unpinned and (explicit_sha256 is not None or require_pin):
        raise ValueError(
            "Cannot combine allow_unpinned with require_pin or explicit manifest_sha256"
        )
    if explicit_sha256 is not None:
        return normalize_sha256(explicit_sha256)
    if allow_unpinned or not require_pin:
        return None
    return load_manifest_pin(pin_path or project_root / DEFAULT_MANIFEST_PIN_PATH)


def ensure_built_frontend_assets(bundle_output_dir: Path) -> Path:
    manifest_path = bundle_output_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(
            f"Built frontend assets not found at {manifest_path}. "
            "Run 'homodgcat build web' first, or use 'homodgcat dev' for live development."
        )
    return manifest_path


def normalize_voice_url(raw: str) -> str:
    cleaned = raw.strip()
    if not cleaned or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError(f"Invalid voice URL {raw!r}: expected an http(s) URL without whitespace")
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Invalid voice URL {raw!r}: expected an http:// or https:// URL")
    if parsed.query or parsed.fragment:
        raise ValueError(f"Invalid voice URL {raw!r}: query strings and fragments are not allowed")
    return cleaned.rstrip("/")


class WebSettings(msgspec.Struct, frozen=True, kw_only=True):
    bundle_dir: Path
    manifest_sha256: str | None = None
    verify_checksums: bool = False
    dev_mode: bool = False
    debug: bool = False
    web_root: Path
    bundle_output_dir: Path
    asset_url: str = "/static/"
    vite_port: int = 5173
    vite_set_environment: bool = False
    trusted_proxies: str | None = "127.0.0.1,::1"
    cache_max_entries: int = 512
    max_concurrency: int = 8
    log_json: bool = True
    log_level: str = "INFO"
    voice_url: str | None = None
    voice_dir: Path | None = None
    voice_refresh_seconds: int = 900

    def __post_init__(self) -> None:
        if self.voice_url is not None and self.voice_dir is not None:
            raise ValueError("Cannot combine HOMODGCAT_VOICE_URL and HOMODGCAT_VOICE_DIR")
        if self.voice_url is not None:
            normalize_voice_url(self.voice_url)
        if self.voice_dir is not None and not self.voice_dir.is_dir():
            raise ValueError(
                f"Invalid HOMODGCAT_VOICE_DIR: directory does not exist: {self.voice_dir}"
            )
        if self.voice_refresh_seconds < 0:
            raise ValueError(
                f"HOMODGCAT_VOICE_REFRESH_SECONDS must be >= 0, got {self.voice_refresh_seconds}"
            )


def load_web_settings() -> WebSettings:
    env, root = os.getenv, default_project_root()
    web_root = Path(env("HOMODGCAT_WEB_ROOT", str(root / "web"))).resolve()
    dev = _parse_bool_env(
        "HOMODGCAT_DEV_MODE" if env("HOMODGCAT_DEV_MODE") is not None else "VITE_DEV_MODE", False
    )
    debug = _parse_bool_env("HOMODGCAT_DEBUG", dev)
    allow_unp = _parse_bool_env("HOMODGCAT_ALLOW_UNPINNED", False)
    req_pin = _parse_bool_env("HOMODGCAT_REQUIRE_PIN", False)
    if allow_unp and req_pin:
        raise ValueError(
            "Cannot combine allow_unpinned with require_pin or explicit manifest_sha256"
        )
    asset_url = env("ASSET_URL", "/static/").strip()
    if not asset_url.startswith(("/", "http://", "https://")):
        raise ValueError(f"Invalid ASSET_URL {asset_url!r}: expected '/...' or http(s) URL")
    voice_url: str | None = None
    if raw_url := (env("HOMODGCAT_VOICE_URL") or "").strip():
        try:
            voice_url = normalize_voice_url(raw_url)
        except ValueError as exc:
            raise ValueError(f"Invalid HOMODGCAT_VOICE_URL={raw_url!r}: {exc}") from exc
    raw_dir, trusted = (env("HOMODGCAT_VOICE_DIR") or "").strip(), env("LITESTAR_TRUSTED_PROXIES")
    return WebSettings(
        bundle_dir=Path(env("HOMODGCAT_BUNDLE", str(root / "dist" / "bundle"))).resolve(),
        manifest_sha256=resolve_manifest_pin(
            root,
            explicit_sha256=env("HOMODGCAT_MANIFEST_SHA256"),
            require_pin=req_pin and not dev,
            allow_unpinned=allow_unp,
        ),
        verify_checksums=_parse_bool_env("HOMODGCAT_VERIFY_CHECKSUMS", False),
        dev_mode=dev,
        debug=debug,
        web_root=web_root,
        bundle_output_dir=Path(env("HOMODGCAT_ASSETS_DIR", str(web_root / "dist"))).resolve(),
        asset_url=asset_url,
        vite_port=_parse_int_env("VITE_PORT", 5173, 1, 65535),
        vite_set_environment=_parse_bool_env("HOMODGCAT_VITE_SET_ENVIRONMENT", dev),
        trusted_proxies="127.0.0.1,::1" if trusted is None else (trusted or None),
        cache_max_entries=_parse_int_env("HOMODGCAT_CACHE_MAX_ENTRIES", 512, 0),
        max_concurrency=_parse_int_env("HOMODGCAT_MAX_CONCURRENCY", 8, 1),
        log_json=_parse_bool_env("HOMODGCAT_LOG_JSON", not dev),
        log_level=env("HOMODGCAT_LOG_LEVEL", "DEBUG" if debug else "INFO").strip().upper(),
        voice_url=voice_url,
        voice_dir=Path(raw_dir).expanduser().resolve() if raw_dir else None,
        voice_refresh_seconds=_parse_int_env("HOMODGCAT_VOICE_REFRESH_SECONDS", 900, 0),
    )
