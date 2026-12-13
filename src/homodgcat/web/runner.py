from __future__ import annotations

import os
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path

import msgspec
from litestar.cli.main import litestar_group

APP_IMPORT_PATH = "homodgcat.web.app:create_app"


class ServeOptions(msgspec.Struct, frozen=True, kw_only=True):
    bundle_dir: Path
    host: str = "127.0.0.1"
    port: int = 8000
    workers: int = 1
    dev: bool = False
    reload: bool | None = None
    manifest_sha256: str | None = None
    allow_unpinned: bool = False
    verify_checksums: bool = False
    log_level: str | None = None
    log_json: bool | None = None


def build_serve_env(options: ServeOptions) -> dict[str, str | None]:
    env: dict[str, str | None] = {
        "LITESTAR_APP": APP_IMPORT_PATH,
        "HOMODGCAT_BUNDLE": str(options.bundle_dir.resolve()),
        "HOMODGCAT_DEV_MODE": "1" if options.dev else "0",
        "HOMODGCAT_DEBUG": "1" if options.dev else "0",
        "HOMODGCAT_VITE_SET_ENVIRONMENT": "1" if options.dev else "0",
        "HOMODGCAT_ALLOW_UNPINNED": "1" if options.allow_unpinned else "0",
        "HOMODGCAT_VERIFY_CHECKSUMS": "1" if options.verify_checksums else "0",
        "HOMODGCAT_MANIFEST_SHA256": options.manifest_sha256,
    }
    if options.log_level is not None:
        env["HOMODGCAT_LOG_LEVEL"] = options.log_level
    if options.log_json is not None:
        env["HOMODGCAT_LOG_JSON"] = "1" if options.log_json else "0"
    return env


def build_litestar_run_args(options: ServeOptions) -> list[str]:
    use_reload = options.dev if options.reload is None else options.reload
    args = [
        "--app",
        APP_IMPORT_PATH,
        "run",
        "--host",
        options.host,
        "--port",
        str(options.port),
        "--workers",
        str(options.workers),
        "--static-path-expires",
        "0" if options.dev else "31536000",
    ]
    if use_reload:
        args.append("--reload")
    if options.dev:
        args.append("--debug")
    return args


@contextmanager
def _scoped_env(overrides: Mapping[str, str | None]) -> Generator[None]:
    previous: dict[str, str | None] = {key: os.environ.get(key) for key in overrides}
    for key, value in overrides.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    try:
        yield
    finally:
        for key, old_value in previous.items():
            if old_value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old_value


def run_web_server(options: ServeOptions) -> None:
    env_overrides = build_serve_env(options)
    cli_args = build_litestar_run_args(options)
    with _scoped_env(env_overrides):
        litestar_group.main(
            args=cli_args,
            prog_name="homodgcat serve",
            standalone_mode=False,
        )
