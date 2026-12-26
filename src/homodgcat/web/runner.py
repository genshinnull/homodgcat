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

from homodgcat.web.settings import default_project_root, ensure_built_frontend_assets
from homodgcat.web.typegen import sync_typescript_types

APP_IMPORT_PATH = "homodgcat.web.app:create_app"


class _ServerOptions(msgspec.Struct, frozen=True, kw_only=True):
    bundle_dir: Path
    host: str = "127.0.0.1"
    port: int = 8000
    manifest_sha256: str | None = None
    verify_checksums: bool = False
    log_level: str | None = None
    log_json: bool | None = None
    voice_url: str | None = None
    voice_dir: Path | None = None


class ServeOptions(_ServerOptions, frozen=True, kw_only=True):
    workers: int = 1
    require_pin: bool = False


class DevOptions(_ServerOptions, frozen=True, kw_only=True):
    vite_port: int | None = None
    reload: bool = True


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
    project_root: Path | None = None, *, web_root: Path | None = None
) -> tuple[Path, ...]:
    root = default_project_root() if project_root is None else project_root.resolve()
    tpl = (root / "web" / "templates") if web_root is None else (web_root / "templates")
    return tuple(p.resolve() for p in (root / "src" / "homodgcat", tpl) if p.is_dir())


def ensure_pnpm_available() -> str:
    if (pnpm := shutil.which("pnpm")) is None:
        raise RuntimeError(
            "pnpm not found on PATH. Install Node 26+ and pnpm to build web assets "
            "or run 'homodgcat dev'."
        )
    return pnpm


def _run_checked(
    cmd: list[str],
    *,
    env: Mapping[str, str],
    capture: bool,
    err_prefix: str,
    cwd: Path | None = None,
    verbose: bool = False,
    sep: str = ": ",
) -> None:
    proc = subprocess.run(
        cmd, cwd=cwd, env=env, capture_output=capture, text=True, encoding="utf-8", check=False
    )
    if capture and verbose:
        sys.stderr.write((proc.stdout or "") + (proc.stderr or ""))
    if proc.returncode != 0:
        detail = (
            "\n".join(p for p in ((proc.stderr or "").strip(), (proc.stdout or "").strip()) if p)
            if capture
            else ""
        )
        raise RuntimeError(
            f"{err_prefix} (exit code {proc.returncode}){f'{sep}{detail}' if detail else ''}"
        )


def ensure_web_dependencies(web_root: Path, *, capture_output: bool = False) -> bool:
    if (web_root / "node_modules" / ".modules.yaml").is_file():
        return False
    _run_checked(
        [ensure_pnpm_available(), "install"],
        cwd=web_root,
        env={**os.environ, "HOMODGCAT_SKIP_TYPEGEN": "1"},
        capture=capture_output,
        err_prefix=f"pnpm install failed in {web_root}",
    )
    return True


def _base_env(dev: bool, vite_env: bool, require_pin: bool = False) -> dict[str, str | None]:
    return {
        "LITESTAR_APP": APP_IMPORT_PATH,
        "HOMODGCAT_DEV_MODE": "1" if dev else "0",
        "HOMODGCAT_DEBUG": "1" if dev else "0",
        "HOMODGCAT_VITE_SET_ENVIRONMENT": "1" if vite_env else "0",
        "HOMODGCAT_REQUIRE_PIN": "1" if require_pin else "0",
        "HOMODGCAT_ALLOW_UNPINNED": "0",
        "HOMODGCAT_MANIFEST_SHA256": None,
        "HOMODGCAT_VOICE_URL": None,
        "HOMODGCAT_VOICE_DIR": None,
        "VITE_ENABLED": None,
        "VITE_PROXY_MODE": None,
    }


def _server_env(opts: _ServerOptions, dev: bool, require_pin: bool) -> dict[str, str | None]:
    voice_dir = str(opts.voice_dir.resolve()) if opts.voice_dir is not None else None
    env = _base_env(dev, dev, require_pin) | {
        "HOMODGCAT_BUNDLE": str(opts.bundle_dir.resolve()),
        "HOMODGCAT_VERIFY_CHECKSUMS": "1" if opts.verify_checksums else "0",
        "HOMODGCAT_MANIFEST_SHA256": opts.manifest_sha256,
        "HOMODGCAT_VOICE_URL": opts.voice_url,
        "HOMODGCAT_VOICE_DIR": voice_dir,
    }
    if opts.log_level is not None:
        env["HOMODGCAT_LOG_LEVEL"] = opts.log_level
    if opts.log_json is not None:
        env["HOMODGCAT_LOG_JSON"] = "1" if opts.log_json else "0"
    return env


def build_serve_env(options: ServeOptions) -> dict[str, str | None]:
    return _server_env(options, False, options.require_pin)


def build_dev_env(options: DevOptions) -> dict[str, str | None]:
    vite_port = str(options.vite_port) if options.vite_port is not None else None
    return _server_env(options, True, False) | {
        "HOMODGCAT_SKIP_TYPEGEN": "1",
        "VITE_PORT": vite_port,
    }


def build_web_build_env(
    options: WebBuildOptions, *, web_root: Path, bundle_output_dir: Path
) -> dict[str, str | None]:
    env = _base_env(False, True) | {
        "HOMODGCAT_WEB_ROOT": str(web_root),
        "HOMODGCAT_ASSETS_DIR": str(bundle_output_dir),
        "HOMODGCAT_SKIP_TYPEGEN": "1",
    }
    return env | ({"ASSET_URL": options.asset_url} if options.asset_url is not None else {})


def _run_args(opts: _ServerOptions, workers: int, static_expires: str) -> list[str]:
    base = ["--app", APP_IMPORT_PATH, "run", "--host", opts.host, "--port", str(opts.port)]
    return [*base, "--workers", str(workers), "--static-path-expires", static_expires]


def build_litestar_run_args(options: ServeOptions) -> list[str]:
    return _run_args(options, options.workers, "31536000")


def build_litestar_dev_args(
    options: DevOptions, *, reload_paths: tuple[Path, ...] | None = None
) -> list[str]:
    args = [*_run_args(options, 1, "0"), "--debug"]
    if options.reload:
        paths = default_dev_reload_paths() if reload_paths is None else reload_paths
        args.extend(["--reload", *(x for p in paths for x in ("--reload-paths", str(p)))])
    return args


def build_litestar_assets_build_args(options: WebBuildOptions) -> list[str]:
    flag = ["--quiet"] if options.quiet else ["--verbose"] if options.verbose else []
    return ["--app", APP_IMPORT_PATH, "assets", "build", *flag]


def _apply_env(mapping: Mapping[str, str | None]) -> None:
    for k, v in mapping.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


@contextmanager
def _scoped_env(overrides: Mapping[str, str | None]) -> Generator[None]:
    prev = {k: os.environ.get(k) for k in overrides}
    _apply_env(overrides)
    try:
        yield
    finally:
        _apply_env(prev)


def _resolve_web_paths(
    web_root: Path | None = None, bundle_output_dir: Path | None = None
) -> tuple[Path, Path]:
    w = (
        web_root or Path(os.getenv("HOMODGCAT_WEB_ROOT", str(default_project_root() / "web")))
    ).resolve()
    o = (bundle_output_dir or Path(os.getenv("HOMODGCAT_ASSETS_DIR", str(w / "dist")))).resolve()
    return w, o


def _run_litestar(env: Mapping[str, str | None], args: list[str], prog_name: str) -> None:
    with _scoped_env(env):
        litestar_group.main(args=args, prog_name=prog_name, standalone_mode=False)


def run_web_server(options: ServeOptions) -> None:
    _, out_dir = _resolve_web_paths()
    ensure_built_frontend_assets(out_dir)
    _run_litestar(build_serve_env(options), build_litestar_run_args(options), "homodgcat serve")


def run_dev_server(options: DevOptions) -> None:
    web_root, out_dir = _resolve_web_paths()
    ensure_pnpm_available()
    sync_typescript_types(web_root / "src" / "generated" / "types.ts")
    ensure_web_dependencies(web_root)
    for name in ("hot", "hot.hmr"):
        (out_dir / name).unlink(missing_ok=True)
    args = build_litestar_dev_args(
        options, reload_paths=default_dev_reload_paths(web_root=web_root)
    )
    try:
        _run_litestar(build_dev_env(options), args, "homodgcat dev")
    finally:
        for path in (out_dir / "hot", out_dir / "hot.hmr", web_root / ".litestar.json"):
            path.unlink(missing_ok=True)


def run_web_build(options: WebBuildOptions | None = None) -> WebBuildResult:
    opts = WebBuildOptions() if options is None else options
    web_root, out_dir = _resolve_web_paths(opts.web_root, opts.bundle_output_dir)
    if not web_root.is_dir():
        raise FileNotFoundError(f"Web directory not found: {web_root}")
    ensure_pnpm_available()
    types_path, types_updated = sync_typescript_types(web_root / "src" / "generated" / "types.ts")
    capture = opts.capture_output or opts.quiet
    installed_deps = ensure_web_dependencies(web_root, capture_output=capture)
    ov = build_web_build_env(opts, web_root=web_root, bundle_output_dir=out_dir)
    proc_env = {k: v for k, v in os.environ.items() if k not in ov} | {
        k: v for k, v in ov.items() if v is not None
    }
    try:
        _run_checked(
            [sys.executable, "-m", "litestar", *build_litestar_assets_build_args(opts)],
            env=proc_env,
            capture=capture,
            verbose=opts.verbose,
            err_prefix="Frontend asset build failed",
            sep=":\n",
        )
    finally:
        (web_root / ".litestar.json").unlink(missing_ok=True)
    manifest_path = ensure_built_frontend_assets(out_dir)
    raw = msgspec.json.decode(manifest_path.read_bytes())
    files = [
        c
        for c in out_dir.rglob("*")
        if c.is_file() and c.name != ".DS_Store" and not c.name.startswith("._")
    ]
    return WebBuildResult(
        assets_dir=str(out_dir),
        manifest_path=str(manifest_path),
        types_path=str(types_path),
        types_updated=types_updated,
        installed_deps=installed_deps,
        entry_count=len(raw) if isinstance(raw, dict) else 0,
        asset_count=len(files),
        total_size_bytes=sum(c.stat().st_size for c in files),
    )
