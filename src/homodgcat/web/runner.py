from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path

import msgspec
from litestar.cli.main import litestar_group

from homodgcat.web.settings import (
    default_project_root,
    ensure_built_frontend_assets,
)
from homodgcat.web.typegen import sync_typescript_types

APP_IMPORT_PATH = "homodgcat.web.app:create_app"


class ServeOptions(msgspec.Struct, frozen=True, kw_only=True):
    bundle_dir: Path
    host: str = "127.0.0.1"
    port: int = 8000
    workers: int = 1
    manifest_sha256: str | None = None
    require_pin: bool = False
    verify_checksums: bool = False
    log_level: str | None = None
    log_json: bool | None = None
    voice_url: str | None = None
    voice_dir: Path | None = None


class DevOptions(msgspec.Struct, frozen=True, kw_only=True):
    bundle_dir: Path
    host: str = "127.0.0.1"
    port: int = 8000
    vite_port: int | None = None
    reload: bool = True
    manifest_sha256: str | None = None
    verify_checksums: bool = False
    log_level: str | None = None
    log_json: bool | None = None
    voice_url: str | None = None
    voice_dir: Path | None = None


class WebBuildOptions(msgspec.Struct, frozen=True, kw_only=True):
    web_root: Path | None = None
    bundle_output_dir: Path | None = None
    asset_url: str | None = None
    quiet: bool = False
    verbose: bool = False
    capture_output: bool = False


class WebBuildResult(msgspec.Struct, frozen=True, kw_only=True):
    assets_dir: str
    manifest_path: str
    types_path: str
    types_updated: bool
    installed_deps: bool
    entry_count: int
    asset_count: int
    total_size_bytes: int


def default_dev_reload_paths(
    project_root: Path | None = None,
    *,
    web_root: Path | None = None,
) -> tuple[Path, ...]:
    root = default_project_root() if project_root is None else project_root.resolve()
    templates_dir = (root / "web" / "templates") if web_root is None else (web_root / "templates")
    candidates = (
        root / "src" / "homodgcat",
        templates_dir,
    )
    return tuple(path.resolve() for path in candidates if path.is_dir())


def ensure_pnpm_available() -> str:
    pnpm_bin = shutil.which("pnpm")
    if pnpm_bin is None:
        msg = (
            "pnpm not found on PATH. Install Node 26+ and pnpm to build web assets "
            "or run 'homodgcat dev'."
        )
        raise RuntimeError(msg)
    return pnpm_bin


def ensure_web_dependencies(
    web_root: Path,
    *,
    capture_output: bool = False,
) -> bool:
    if (web_root / "node_modules" / ".modules.yaml").is_file():
        return False
    pnpm_bin = ensure_pnpm_available()
    env = {**os.environ, "HOMODGCAT_SKIP_TYPEGEN": "1"}
    proc = subprocess.run(
        [pnpm_bin, "install"],
        cwd=web_root,
        env=env,
        capture_output=capture_output,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if proc.returncode != 0:
        detail = (
            ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip() if capture_output else ""
        )
        suffix = f": {detail}" if detail else ""
        msg = f"pnpm install failed in {web_root} (exit code {proc.returncode}){suffix}"
        raise RuntimeError(msg)
    return True


def build_serve_env(options: ServeOptions) -> dict[str, str | None]:
    env: dict[str, str | None] = {
        "LITESTAR_APP": APP_IMPORT_PATH,
        "HOMODGCAT_BUNDLE": str(options.bundle_dir.resolve()),
        "HOMODGCAT_DEV_MODE": "0",
        "HOMODGCAT_DEBUG": "0",
        "HOMODGCAT_VITE_SET_ENVIRONMENT": "0",
        "HOMODGCAT_REQUIRE_PIN": "1" if options.require_pin else "0",
        "HOMODGCAT_ALLOW_UNPINNED": "0",
        "HOMODGCAT_VERIFY_CHECKSUMS": "1" if options.verify_checksums else "0",
        "HOMODGCAT_MANIFEST_SHA256": options.manifest_sha256,
        "HOMODGCAT_VOICE_URL": options.voice_url,
        "HOMODGCAT_VOICE_DIR": (
            str(options.voice_dir.resolve()) if options.voice_dir is not None else None
        ),
        "VITE_ENABLED": None,
        "VITE_PROXY_MODE": None,
    }
    if options.log_level is not None:
        env["HOMODGCAT_LOG_LEVEL"] = options.log_level
    if options.log_json is not None:
        env["HOMODGCAT_LOG_JSON"] = "1" if options.log_json else "0"
    return env


def build_litestar_run_args(options: ServeOptions) -> list[str]:
    return [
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
        "31536000",
    ]


def build_dev_env(options: DevOptions) -> dict[str, str | None]:
    env: dict[str, str | None] = {
        "LITESTAR_APP": APP_IMPORT_PATH,
        "HOMODGCAT_BUNDLE": str(options.bundle_dir.resolve()),
        "HOMODGCAT_DEV_MODE": "1",
        "HOMODGCAT_DEBUG": "1",
        "HOMODGCAT_VITE_SET_ENVIRONMENT": "1",
        "HOMODGCAT_REQUIRE_PIN": "0",
        "HOMODGCAT_ALLOW_UNPINNED": "0",
        "HOMODGCAT_VERIFY_CHECKSUMS": "1" if options.verify_checksums else "0",
        "HOMODGCAT_MANIFEST_SHA256": options.manifest_sha256,
        "HOMODGCAT_VOICE_URL": options.voice_url,
        "HOMODGCAT_VOICE_DIR": (
            str(options.voice_dir.resolve()) if options.voice_dir is not None else None
        ),
        "HOMODGCAT_SKIP_TYPEGEN": "1",
        "VITE_ENABLED": None,
        "VITE_PROXY_MODE": None,
        "VITE_PORT": str(options.vite_port) if options.vite_port is not None else None,
    }
    if options.log_level is not None:
        env["HOMODGCAT_LOG_LEVEL"] = options.log_level
    if options.log_json is not None:
        env["HOMODGCAT_LOG_JSON"] = "1" if options.log_json else "0"
    return env


def build_litestar_dev_args(
    options: DevOptions,
    *,
    reload_paths: tuple[Path, ...] | None = None,
) -> list[str]:
    args = [
        "--app",
        APP_IMPORT_PATH,
        "run",
        "--host",
        options.host,
        "--port",
        str(options.port),
        "--workers",
        "1",
        "--static-path-expires",
        "0",
        "--debug",
    ]
    if options.reload:
        resolved_paths = default_dev_reload_paths() if reload_paths is None else reload_paths
        args.append("--reload")
        for path in resolved_paths:
            args.extend(["--reload-paths", str(path)])
    return args


def build_web_build_env(
    options: WebBuildOptions,
    *,
    web_root: Path,
    bundle_output_dir: Path,
) -> dict[str, str | None]:
    env: dict[str, str | None] = {
        "LITESTAR_APP": APP_IMPORT_PATH,
        "HOMODGCAT_WEB_ROOT": str(web_root),
        "HOMODGCAT_ASSETS_DIR": str(bundle_output_dir),
        "HOMODGCAT_DEV_MODE": "0",
        "HOMODGCAT_DEBUG": "0",
        "HOMODGCAT_VITE_SET_ENVIRONMENT": "1",
        "HOMODGCAT_REQUIRE_PIN": "0",
        "HOMODGCAT_ALLOW_UNPINNED": "0",
        "HOMODGCAT_MANIFEST_SHA256": None,
        "HOMODGCAT_VOICE_URL": None,
        "HOMODGCAT_VOICE_DIR": None,
        "HOMODGCAT_SKIP_TYPEGEN": "1",
        "VITE_ENABLED": None,
        "VITE_PROXY_MODE": None,
    }
    if options.asset_url is not None:
        env["ASSET_URL"] = options.asset_url
    return env


def build_litestar_assets_build_args(options: WebBuildOptions) -> list[str]:
    args = ["--app", APP_IMPORT_PATH, "assets", "build"]
    if options.quiet:
        args.append("--quiet")
    elif options.verbose:
        args.append("--verbose")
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


def _resolve_web_paths(
    web_root: Path | None = None,
    bundle_output_dir: Path | None = None,
) -> tuple[Path, Path]:
    project_root = default_project_root()
    resolved_web_root = (
        Path(os.getenv("HOMODGCAT_WEB_ROOT", str(project_root / "web"))).resolve()
        if web_root is None
        else web_root.resolve()
    )
    resolved_output_dir = (
        Path(os.getenv("HOMODGCAT_ASSETS_DIR", str(resolved_web_root / "dist"))).resolve()
        if bundle_output_dir is None
        else bundle_output_dir.resolve()
    )
    return resolved_web_root, resolved_output_dir


def run_web_server(options: ServeOptions) -> None:
    _, bundle_output_dir = _resolve_web_paths()
    ensure_built_frontend_assets(bundle_output_dir)
    env_overrides = build_serve_env(options)
    cli_args = build_litestar_run_args(options)
    with _scoped_env(env_overrides):
        litestar_group.main(
            args=cli_args,
            prog_name="homodgcat serve",
            standalone_mode=False,
        )


def _cleanup_dev_artifacts(web_root: Path, bundle_output_dir: Path) -> None:
    for path in (
        bundle_output_dir / "hot",
        bundle_output_dir / "hot.hmr",
        web_root / ".litestar.json",
    ):
        path.unlink(missing_ok=True)


def run_dev_server(options: DevOptions) -> None:
    web_root, bundle_output_dir = _resolve_web_paths()
    ensure_pnpm_available()
    sync_typescript_types(web_root / "src" / "generated" / "types.ts")
    ensure_web_dependencies(web_root)
    for hot_name in ("hot", "hot.hmr"):
        (bundle_output_dir / hot_name).unlink(missing_ok=True)
    env_overrides = build_dev_env(options)
    cli_args = build_litestar_dev_args(
        options,
        reload_paths=default_dev_reload_paths(web_root=web_root),
    )
    try:
        with _scoped_env(env_overrides):
            litestar_group.main(
                args=cli_args,
                prog_name="homodgcat dev",
                standalone_mode=False,
            )
    finally:
        _cleanup_dev_artifacts(web_root, bundle_output_dir)


def _summarize_built_assets(
    assets_dir: Path,
    manifest_path: Path,
    *,
    types_path: Path,
    types_updated: bool,
    installed_deps: bool,
) -> WebBuildResult:
    raw_manifest = msgspec.json.decode(manifest_path.read_bytes())
    entry_count = len(raw_manifest) if isinstance(raw_manifest, dict) else 0
    files = [
        child
        for child in assets_dir.rglob("*")
        if child.is_file() and child.name != ".DS_Store" and not child.name.startswith("._")
    ]
    total_size = sum(child.stat().st_size for child in files)
    return WebBuildResult(
        assets_dir=str(assets_dir),
        manifest_path=str(manifest_path),
        types_path=str(types_path),
        types_updated=types_updated,
        installed_deps=installed_deps,
        entry_count=entry_count,
        asset_count=len(files),
        total_size_bytes=total_size,
    )


def run_web_build(options: WebBuildOptions | None = None) -> WebBuildResult:
    opts = WebBuildOptions() if options is None else options
    web_root, bundle_output_dir = _resolve_web_paths(opts.web_root, opts.bundle_output_dir)
    if not web_root.is_dir():
        msg = f"Web directory not found: {web_root}"
        raise FileNotFoundError(msg)
    ensure_pnpm_available()
    types_path, types_updated = sync_typescript_types(web_root / "src" / "generated" / "types.ts")
    capture = opts.capture_output or opts.quiet
    installed_deps = ensure_web_dependencies(web_root, capture_output=capture)
    env_overrides = build_web_build_env(
        opts, web_root=web_root, bundle_output_dir=bundle_output_dir
    )
    cli_args = build_litestar_assets_build_args(opts)
    proc_env = {k: v for k, v in os.environ.items() if k not in env_overrides}
    proc_env.update({k: v for k, v in env_overrides.items() if v is not None})
    bridge_path = web_root / ".litestar.json"
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "litestar", *cli_args],
            env=proc_env,
            capture_output=capture,
            text=True,
            encoding="utf-8",
            check=False,
        )
    finally:
        bridge_path.unlink(missing_ok=True)
    if capture and opts.verbose and proc.stdout:
        sys.stderr.write(proc.stdout)
    if capture and opts.verbose and proc.stderr:
        sys.stderr.write(proc.stderr)
    if proc.returncode != 0:
        detail = (
            "\n".join(part for part in (proc.stderr.strip(), proc.stdout.strip()) if part)
            if capture
            else ""
        )
        suffix = f":\n{detail}" if detail else ""
        msg = f"Frontend asset build failed (exit code {proc.returncode}){suffix}"
        raise RuntimeError(msg)
    manifest_path = ensure_built_frontend_assets(bundle_output_dir)
    return _summarize_built_assets(
        bundle_output_dir,
        manifest_path,
        types_path=types_path,
        types_updated=types_updated,
        installed_deps=installed_deps,
    )
