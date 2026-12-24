from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

import msgspec

from homodgcat.bundle.manifest import normalize_sha256
from homodgcat.config.loader import load_manifest_pin
from homodgcat.config.models import DEFAULT_MANIFEST_PIN_PATH

_TRUE_VALUES: frozenset[str] = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES: frozenset[str] = frozenset({"0", "false", "no", "off"})


def _parse_bool_env(name: str, *, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    normalized = raw.strip().lower()
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False
    msg = f"Invalid boolean environment variable {name}={raw!r}"
    raise ValueError(msg)


def _parse_int_env(
    name: str,
    *,
    default: int,
    minimum: int = 0,
    maximum: int | None = None,
) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        msg = f"Invalid integer environment variable {name}={raw!r}"
        raise ValueError(msg) from exc
    if value < minimum:
        msg = f"Environment variable {name} must be >= {minimum}, got {value}"
        raise ValueError(msg)
    if maximum is not None and value > maximum:
        msg = f"Environment variable {name} must be <= {maximum}, got {value}"
        raise ValueError(msg)
    return value


def default_project_root() -> Path:
    cwd = Path.cwd()
    if (cwd / "web").is_dir():
        return cwd
    candidate = Path(__file__).resolve().parents[3]
    if (candidate / "web").is_dir():
        return candidate
    return cwd


def resolve_manifest_pin(
    project_root: Path,
    *,
    explicit_sha256: str | None = None,
    require_pin: bool = False,
    allow_unpinned: bool = False,
    pin_path: Path | None = None,
) -> str | None:
    if allow_unpinned and (explicit_sha256 is not None or require_pin):
        msg = "Cannot combine allow_unpinned with require_pin or explicit manifest_sha256"
        raise ValueError(msg)
    if explicit_sha256 is not None:
        return normalize_sha256(explicit_sha256)
    if allow_unpinned or not require_pin:
        return None
    resolved_pin = (project_root / DEFAULT_MANIFEST_PIN_PATH) if pin_path is None else pin_path
    return load_manifest_pin(resolved_pin)


def ensure_built_frontend_assets(bundle_output_dir: Path) -> Path:
    manifest_path = bundle_output_dir / "manifest.json"
    if not manifest_path.is_file():
        msg = (
            f"Built frontend assets not found at {manifest_path}. "
            "Run 'homodgcat build web' first, or use 'homodgcat dev' for live development."
        )
        raise FileNotFoundError(msg)
    return manifest_path


def normalize_voice_url(raw: str) -> str:
    cleaned = raw.strip()
    if not cleaned or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        msg = f"Invalid voice URL {raw!r}: expected an http(s) URL without whitespace"
        raise ValueError(msg)
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        msg = f"Invalid voice URL {raw!r}: expected an http:// or https:// URL"
        raise ValueError(msg)
    if parsed.query or parsed.fragment:
        msg = f"Invalid voice URL {raw!r}: query strings and fragments are not allowed"
        raise ValueError(msg)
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
            msg = "Cannot combine HOMODGCAT_VOICE_URL and HOMODGCAT_VOICE_DIR"
            raise ValueError(msg)
        if self.voice_url is not None:
            normalize_voice_url(self.voice_url)
        if self.voice_dir is not None and not self.voice_dir.is_dir():
            msg = f"Voice directory does not exist or is not a directory: {self.voice_dir}"
            raise ValueError(msg)
        if self.voice_refresh_seconds < 0:
            msg = f"HOMODGCAT_VOICE_REFRESH_SECONDS must be >= 0, got {self.voice_refresh_seconds}"
            raise ValueError(msg)


def load_web_settings() -> WebSettings:
    project_root = default_project_root()
    web_root = Path(os.getenv("HOMODGCAT_WEB_ROOT", str(project_root / "web"))).resolve()
    bundle_dir = Path(
        os.getenv("HOMODGCAT_BUNDLE", str(project_root / "dist" / "bundle"))
    ).resolve()
    bundle_output_dir = Path(os.getenv("HOMODGCAT_ASSETS_DIR", str(web_root / "dist"))).resolve()
    dev_mode = (
        _parse_bool_env("HOMODGCAT_DEV_MODE", default=False)
        if os.getenv("HOMODGCAT_DEV_MODE") is not None
        else _parse_bool_env("VITE_DEV_MODE", default=False)
    )
    debug = _parse_bool_env("HOMODGCAT_DEBUG", default=dev_mode)
    log_json = _parse_bool_env("HOMODGCAT_LOG_JSON", default=not dev_mode)
    allow_unpinned = _parse_bool_env("HOMODGCAT_ALLOW_UNPINNED", default=False)
    require_pin = _parse_bool_env("HOMODGCAT_REQUIRE_PIN", default=False)
    explicit_sha256 = os.getenv("HOMODGCAT_MANIFEST_SHA256")
    if allow_unpinned and require_pin:
        msg = "Cannot combine allow_unpinned with require_pin or explicit manifest_sha256"
        raise ValueError(msg)
    manifest_sha256 = resolve_manifest_pin(
        project_root,
        explicit_sha256=explicit_sha256,
        require_pin=require_pin and not dev_mode,
        allow_unpinned=allow_unpinned,
    )
    verify_checksums = _parse_bool_env("HOMODGCAT_VERIFY_CHECKSUMS", default=False)
    asset_url = os.getenv("ASSET_URL", "/static/").strip()
    if not asset_url or not asset_url.startswith(("/", "http://", "https://")):
        msg = (
            f"Invalid ASSET_URL {asset_url!r}: expected a root-relative path ('/...') "
            "or http(s) URL"
        )
        raise ValueError(msg)
    vite_port = _parse_int_env("VITE_PORT", default=5173, minimum=1, maximum=65535)
    vite_set_environment = _parse_bool_env("HOMODGCAT_VITE_SET_ENVIRONMENT", default=dev_mode)
    trusted_proxies_raw = os.getenv("LITESTAR_TRUSTED_PROXIES")
    trusted_proxies = (
        "127.0.0.1,::1" if trusted_proxies_raw is None else (trusted_proxies_raw or None)
    )
    cache_max_entries = _parse_int_env("HOMODGCAT_CACHE_MAX_ENTRIES", default=512, minimum=0)
    max_concurrency = _parse_int_env("HOMODGCAT_MAX_CONCURRENCY", default=8, minimum=1)
    log_level = os.getenv("HOMODGCAT_LOG_LEVEL", "DEBUG" if debug else "INFO").strip().upper()
    raw_voice_url = os.getenv("HOMODGCAT_VOICE_URL")
    voice_url: str | None = None
    if raw_voice_url is not None and raw_voice_url.strip():
        try:
            voice_url = normalize_voice_url(raw_voice_url)
        except ValueError as exc:
            msg = f"Invalid HOMODGCAT_VOICE_URL={raw_voice_url!r}: {exc}"
            raise ValueError(msg) from exc
    raw_voice_dir = os.getenv("HOMODGCAT_VOICE_DIR")
    voice_dir: Path | None = None
    if raw_voice_dir is not None and raw_voice_dir.strip():
        voice_dir = Path(raw_voice_dir.strip()).expanduser().resolve()
        if not voice_dir.is_dir():
            msg = (
                f"Invalid HOMODGCAT_VOICE_DIR={raw_voice_dir!r}: "
                f"directory does not exist: {voice_dir}"
            )
            raise ValueError(msg)
    if voice_url is not None and voice_dir is not None:
        msg = "Cannot combine HOMODGCAT_VOICE_URL and HOMODGCAT_VOICE_DIR"
        raise ValueError(msg)
    voice_refresh_seconds = _parse_int_env(
        "HOMODGCAT_VOICE_REFRESH_SECONDS",
        default=900,
        minimum=0,
    )
    return WebSettings(
        bundle_dir=bundle_dir,
        manifest_sha256=manifest_sha256,
        verify_checksums=verify_checksums,
        dev_mode=dev_mode,
        debug=debug,
        web_root=web_root,
        bundle_output_dir=bundle_output_dir,
        asset_url=asset_url,
        vite_port=vite_port,
        vite_set_environment=vite_set_environment,
        trusted_proxies=trusted_proxies,
        cache_max_entries=cache_max_entries,
        max_concurrency=max_concurrency,
        log_json=log_json,
        log_level=log_level,
        voice_url=voice_url,
        voice_dir=voice_dir,
        voice_refresh_seconds=voice_refresh_seconds,
    )
