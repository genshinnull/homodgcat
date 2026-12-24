from __future__ import annotations

import logging
import os
import sqlite3
import tarfile
import time
from collections.abc import Callable, Generator
from compression import zstd
from contextlib import contextmanager
from dataclasses import dataclass
from http.client import HTTPException
from importlib import metadata
from pathlib import Path
from typing import Protocol, overload, override
from urllib.error import URLError

import click
import msgspec
from click.core import ParameterSource
from litestar_vite.exceptions import LitestarViteError

from homodgcat.bundle import archive, fetch, manifest, models
from homodgcat.bundle.manifest import read_sqlite_stats
from homodgcat.cli import formatting as fmt
from homodgcat.config.loader import (
    load_manifest_pin,
    load_registry,
    load_substitutions,
    write_manifest_pin,
)
from homodgcat.config.models import (
    DEFAULT_MANIFEST_PIN_PATH,
    DEFAULT_SOURCES_PATH,
    ConfigError,
)
from homodgcat.core.logging import configure_logging
from homodgcat.pipeline.builder import build_bundle
from homodgcat.pipeline.checks import SubstitutionCheckReport, check_active_substitutions
from homodgcat.schemas.models import SchemaCheckReport
from homodgcat.schemas.resolver import check_active_schemas
from homodgcat.sources.checker import SourceCheckReport, check_sources
from homodgcat.sources.timeline import load_timeline
from homodgcat.web.runner import (
    DevOptions,
    ServeOptions,
    WebBuildOptions,
    run_dev_server,
    run_web_build,
    run_web_server,
)
from homodgcat.web.settings import (
    default_project_root,
    normalize_voice_url,
    resolve_manifest_pin,
)

_JSON_ENCODER = msgspec.json.Encoder(order="deterministic")
_FILE_PATH_TYPE = click.Path(dir_okay=False, path_type=Path)
_DIR_PATH_TYPE = click.Path(file_okay=False, path_type=Path)
_PATH_TYPE = click.Path(path_type=Path)
_DEFAULT_BUNDLE_DIR = Path("dist/bundle")
_CHECK_SECTIONS: tuple[str, ...] = ("sources", "schemas", "substitutions")
_HANDLED_ERRORS = (
    EOFError,
    HTTPException,
    LitestarViteError,
    OSError,
    URLError,
    ValueError,
    KeyError,
    RuntimeError,
    sqlite3.Error,
    tarfile.TarError,
    zstd.ZstdError,
)


@dataclass(slots=True)
class _CliOptions:
    as_json: bool = False
    quiet: bool = False
    verbose: bool = False


class _StageReporter:
    __slots__ = ("_last_stage_at", "_quiet", "_started_at", "_step_count", "_verbose")

    def __init__(self, options: _CliOptions) -> None:
        self._quiet = options.quiet or (options.as_json and not options.verbose)
        self._verbose = options.verbose
        self._started_at = time.monotonic()
        self._last_stage_at: float | None = None
        self._step_count = 0

    def _echo_lap(self, now: float) -> None:
        if self._verbose and self._last_stage_at is not None:
            click.echo(f"  completed in {now - self._last_stage_at:.2f}s", err=True)

    def on_stage(self, step: int, total: int, label: str) -> None:
        now = time.monotonic()
        if not self._quiet:
            self._echo_lap(now)
            click.echo(f"[{step}/{total}] {label}...", err=True)
        self._last_stage_at = now
        self._step_count += 1

    def finish(self, *, ok: bool = True) -> None:
        if not self._quiet and self._step_count > 0:
            now = time.monotonic()
            self._echo_lap(now)
            click.echo(f"{'Done' if ok else 'Failed'} in {now - self._started_at:.2f}s", err=True)


class _DownloadProgressReporter:
    __slots__ = ("_done", "_last_reported", "_quiet")

    def __init__(self, options: _CliOptions) -> None:
        self._quiet = options.quiet or (options.as_json and not options.verbose)
        self._last_reported = -1
        self._done = False

    def on_progress(self, downloaded: int, total: int | None) -> None:
        if self._quiet or downloaded <= 0:
            return
        if total is not None and total > 0:
            pct = min(100, int((downloaded * 100) / total))
            bucket = pct // 10
            if downloaded >= total:
                if self._done:
                    return
                self._done = True
                self._last_reported = bucket
            elif bucket <= self._last_reported:
                return
            else:
                self._last_reported = bucket
            click.echo(
                f"  downloaded {fmt.format_bytes(downloaded)} / {fmt.format_bytes(total)} ({pct}%)",
                err=True,
            )
        elif self._last_reported < 0 or downloaded - self._last_reported >= 16 * 1024 * 1024:
            self._last_reported = downloaded
            click.echo(f"  downloaded {fmt.format_bytes(downloaded)}", err=True)


class _JsonError(click.ClickException):
    exit_code = 1

    def __init__(self, source: click.ClickException) -> None:
        super().__init__(source.format_message())
        self.error_type = type(source).__name__

    @override
    def show(self, file: object | None = None) -> None:
        _ = file
        _echo_json({"ok": False, "error": self.message, "error_type": self.error_type})


class _JsonUsageError(_JsonError):
    exit_code = 2


class _JsonGroup(click.Group):
    @staticmethod
    def _wrap(exc: click.ClickException) -> _JsonError:
        return _JsonUsageError(exc) if exc.exit_code == 2 else _JsonError(exc)

    @override
    def make_context(
        self,
        info_name: str | None,
        args: list[str],
        parent: click.Context | None = None,
        **extra: object,
    ) -> click.Context:
        want_json = "--json" in (args[: args.index("--")] if "--" in args else args) or bool(
            parent is not None and parent.meta.get("json_errors")
        )
        try:
            ctx = super().make_context(info_name, args, parent=parent, **extra)
        except click.ClickException as exc:
            if want_json and not isinstance(exc, _JsonError):
                raise self._wrap(exc) from exc
            raise
        ctx.meta["json_errors"] = want_json
        return ctx

    @override
    def invoke(self, ctx: click.Context) -> object:
        try:
            return super().invoke(ctx)
        except click.ClickException as exc:
            if ctx.meta.get("json_errors") and not isinstance(exc, _JsonError):
                raise self._wrap(exc) from exc
            raise


class _FunctionDecorator(Protocol):
    def __call__[F: Callable[..., object]](self, func: F, /) -> F: ...


@overload
def _common_options[F: Callable[..., object]](func: F) -> F: ...


@overload
def _common_options(
    *,
    json_help: str = ...,
) -> _FunctionDecorator: ...


def _common_options[F: Callable[..., object]](
    func: F | None = None,
    *,
    json_help: str = "Output structured JSON on stdout (quiet stderr unless -v).",
) -> F | _FunctionDecorator:
    def _decorate[T: Callable[..., object]](target_func: T) -> T:
        for flags, attr_name, help_text in (
            (("-v", "--verbose"), "verbose", "Verbose timing and diagnostics."),
            (("-q", "--quiet"), "quiet", "Suppress progress and warnings."),
            (("--json",), "as_json", json_help),
        ):

            def _set_flag(
                ctx: click.Context, param: click.Parameter, value: bool, target: str = attr_name
            ) -> None:
                _ = param
                if value:
                    setattr(ctx.ensure_object(_CliOptions), target, True)

            target_func = click.option(
                *flags, is_flag=True, expose_value=False, callback=_set_flag, help=help_text
            )(target_func)
        return target_func

    if func is not None:
        return _decorate(func)
    return _decorate


def _echo_json(payload: object) -> None:
    click.echo(msgspec.json.format(_JSON_ENCODER.encode(payload), indent=2).decode("utf-8"))


@contextmanager
def _guarded(options: _CliOptions, reporter: _StageReporter | None = None) -> Generator[None]:
    try:
        yield
    except _HANDLED_ERRORS as exc:
        if reporter is not None:
            reporter.finish(ok=False)
        if options.as_json:
            _echo_json({"ok": False, "error": str(exc), "error_type": type(exc).__name__})
            raise click.exceptions.Exit(1) from exc
        raise click.ClickException(str(exc)) from exc


def _init_options(ctx: click.Context) -> _CliOptions:
    options = ctx.ensure_object(_CliOptions)
    if options.quiet and options.verbose:
        raise click.UsageError("Options --quiet and --verbose are mutually exclusive.", ctx=ctx)
    log_level = (
        logging.DEBUG
        if options.verbose
        else logging.ERROR
        if (options.quiet or options.as_json)
        else logging.WARNING
    )
    ctx.call_on_close(configure_logging(log_level))
    return options


def _version_banner() -> str:
    try:
        return metadata.version("homodgcat")
    except metadata.PackageNotFoundError:
        return "0.0.0"


def _find_enclosing_workspace(start: Path) -> Path | None:
    for candidate in (start, *start.parents):
        if (candidate / "config").is_dir() and (candidate / "web").is_dir():
            return candidate
    return None


def _default_pin_path() -> Path:
    cwd = Path.cwd()
    cwd_pin = cwd / DEFAULT_MANIFEST_PIN_PATH
    if cwd_pin.exists() or cwd_pin.is_symlink():
        return cwd_pin
    if (workspace := _find_enclosing_workspace(cwd.resolve())) is not None:
        ws_pin = workspace / DEFAULT_MANIFEST_PIN_PATH
        if ws_pin.exists() or ws_pin.is_symlink():
            return ws_pin
    return default_project_root() / DEFAULT_MANIFEST_PIN_PATH


def _default_pin_out_path() -> Path:
    cwd = Path.cwd().resolve()
    if (cwd / "config").is_dir():
        return cwd / DEFAULT_MANIFEST_PIN_PATH
    if (workspace := _find_enclosing_workspace(cwd)) is not None:
        return workspace / DEFAULT_MANIFEST_PIN_PATH
    return cwd / DEFAULT_MANIFEST_PIN_PATH


def _evaluate_pin_status(actual_sha256: str) -> tuple[fmt.PinStatus, str | None]:
    pin_path = _default_pin_path()
    if not pin_path.exists() and not pin_path.is_symlink():
        return "unpinned", None
    try:
        pinned = load_manifest_pin(pin_path)
    except ConfigError:
        return "invalid", None
    return ("matched" if actual_sha256 == pinned else "mismatch"), pinned


def _resolve_opt_in_pin(
    ctx: click.Context,
    *,
    require_pin: bool,
    expected_manifest_sha256: str | None,
    allow_env_override: bool,
) -> str | None:
    pin_source = ctx.get_parameter_source("expected_manifest_sha256")
    req_source = ctx.get_parameter_source("require_pin")
    if (
        require_pin
        and req_source == ParameterSource.COMMANDLINE
        and expected_manifest_sha256 is not None
        and pin_source == ParameterSource.COMMANDLINE
    ):
        raise click.UsageError(
            "Options --pin and --manifest-sha256 are mutually exclusive.", ctx=ctx
        )
    effective_explicit = (
        None
        if (require_pin and not allow_env_override and pin_source == ParameterSource.ENVIRONMENT)
        else expected_manifest_sha256
    )
    pin_path = _default_pin_path()
    try:
        return resolve_manifest_pin(
            default_project_root(),
            explicit_sha256=effective_explicit,
            require_pin=require_pin,
            allow_unpinned=False,
            pin_path=pin_path,
        )
    except ConfigError as exc:
        if not pin_path.exists() and not pin_path.is_symlink():
            raise ConfigError(
                f"{exc} (pass --manifest-sha256 <SHA256> to verify against an explicit pin)"
            ) from exc
        raise


def _resolve_default_pin(
    ctx: click.Context,
    *,
    no_pin: bool,
    expected_manifest_sha256: str | None,
) -> str | None:
    pin_source = ctx.get_parameter_source("expected_manifest_sha256")
    if no_pin:
        if expected_manifest_sha256 is not None and pin_source == ParameterSource.COMMANDLINE:
            raise click.UsageError(
                "Options --no-pin and --manifest-sha256 are mutually exclusive.", ctx=ctx
            )
        return None
    pin_path = _default_pin_path()
    try:
        return resolve_manifest_pin(
            default_project_root(),
            explicit_sha256=expected_manifest_sha256,
            require_pin=True,
            allow_unpinned=False,
            pin_path=pin_path,
        )
    except ConfigError as exc:
        if not pin_path.exists() and not pin_path.is_symlink():
            raise ConfigError(
                f"{exc} (pass --manifest-sha256 <SHA256> to verify a specific bundle, "
                "or --no-pin to skip pin verification)"
            ) from exc
        raise


def _ensure_sources_exist(
    sources_path: Path,
    *,
    command_label: str,
    validate_substitutions: bool = True,
) -> None:
    load_registry()
    if validate_substitutions:
        load_substitutions()
    resolved = sources_path.expanduser()
    if not resolved.is_file():
        raise ConfigError(
            f"Local sources config not found: {resolved}. "
            f"'homodgcat {command_label}' requires upstream repos configured in sources.json. "
            "Copy sources.example.json to sources.json to build locally, "
            "or run 'homodgcat fetch' to download the official pre-built bundle."
        )


def _parse_check_sections(ctx: click.Context, raw_values: tuple[str, ...]) -> set[str]:
    if not raw_values:
        return set(_CHECK_SECTIONS)
    selected: set[str] = set()
    for raw in raw_values:
        for token in raw.split(","):
            cleaned = token.strip().lower()
            if not cleaned:
                continue
            if cleaned not in _CHECK_SECTIONS:
                allowed = ", ".join(_CHECK_SECTIONS)
                raise click.BadParameter(
                    f"Invalid check section {cleaned!r}; expected one of: {allowed}",
                    ctx=ctx,
                    param_hint="'--only'",
                )
            selected.add(cleaned)
    if not selected:
        allowed = ", ".join(_CHECK_SECTIONS)
        raise click.BadParameter(
            f"Expected at least one check section ({allowed}).",
            ctx=ctx,
            param_hint="'--only'",
        )
    return selected


def _resolve_voice_options(
    ctx: click.Context,
    *,
    voice_url: str | None,
    voice_dir: Path | None,
) -> tuple[str | None, Path | None]:
    url_source = ctx.get_parameter_source("voice_url")
    dir_source = ctx.get_parameter_source("voice_dir")
    cleaned_url: str | None = None
    if voice_url is not None:
        stripped_url = voice_url.strip()
        if stripped_url:
            try:
                cleaned_url = normalize_voice_url(stripped_url)
            except ValueError as exc:
                raise click.BadParameter(str(exc), ctx=ctx, param_hint="'--voice-url'") from exc
        elif url_source == ParameterSource.COMMANDLINE:
            raise click.BadParameter(
                "Option --voice-url must not be empty.",
                ctx=ctx,
                param_hint="'--voice-url'",
            )
    cleaned_dir: Path | None = None
    if voice_dir is not None:
        raw_dir_str = str(voice_dir).strip()
        if not raw_dir_str:
            if dir_source == ParameterSource.COMMANDLINE:
                raise click.BadParameter(
                    "Option --voice-dir must not be empty.",
                    ctx=ctx,
                    param_hint="'--voice-dir'",
                )
        else:
            cleaned_dir = voice_dir.expanduser().resolve()
    if cleaned_url is not None and cleaned_dir is not None:
        raise click.UsageError(
            "Options --voice-url and --voice-dir are mutually exclusive.",
            ctx=ctx,
        )
    if cleaned_dir is not None:
        if not cleaned_dir.exists():
            raise FileNotFoundError(f"Voice directory not found: {cleaned_dir}")
        if not cleaned_dir.is_dir():
            raise NotADirectoryError(f"Voice path is not a directory: {cleaned_dir}")
    return cleaned_url, cleaned_dir


_SOURCES_OPTION = click.option(
    "--sources",
    "sources_path",
    type=_FILE_PATH_TYPE,
    default=DEFAULT_SOURCES_PATH,
    show_default=True,
    envvar="HOMODGCAT_SOURCES",
    show_envvar=True,
    help="Path to sources.json.",
)
_WORKERS_OPTION = click.option(
    "-w",
    "--workers",
    "workers",
    type=click.IntRange(min=1),
    default=None,
    envvar="HOMODGCAT_WORKERS",
    show_envvar=True,
    help="Worker concurrency limit (defaults to auto from CPU and RAM).",
)


class _Sha256ParamType(click.ParamType[str]):
    name = "sha256"

    @override
    def convert(
        self, value: object, param: click.Parameter | None, ctx: click.Context | None
    ) -> str:
        try:
            return manifest.normalize_sha256(str(value))
        except ValueError as exc:
            self.fail(str(exc), param, ctx)


class _StrictEnvOption(click.Option):
    @override
    def resolve_envvar_value(self, ctx: click.Context) -> str | None:
        if isinstance(self.envvar, str) and self.envvar in os.environ:
            return os.environ[self.envvar]
        return super().resolve_envvar_value(ctx)


_MANIFEST_SHA256_OPTION = click.option(
    "--manifest-sha256",
    "expected_manifest_sha256",
    cls=_StrictEnvOption,
    type=_Sha256ParamType(),
    default=None,
    envvar="HOMODGCAT_MANIFEST_SHA256",
    show_envvar=True,
    help=f"Expected SHA-256 hex digest of {models.MANIFEST_FILENAME}.",
)
_VOICE_URL_OPTION = click.option(
    "--voice-url",
    "voice_url",
    default=None,
    envvar="HOMODGCAT_VOICE_URL",
    show_envvar=True,
    help="Base URL for optional dialogue voice audio (mutually exclusive with --voice-dir).",
)
_VOICE_DIR_OPTION = click.option(
    "--voice-dir",
    "voice_dir",
    type=_DIR_PATH_TYPE,
    default=None,
    envvar="HOMODGCAT_VOICE_DIR",
    show_envvar=True,
    help="Local directory for optional dialogue voice audio (mutually exclusive with --voice-url).",
)


@click.group(
    cls=_JsonGroup, help="homodgcat — Genshin Impact localized text pipeline, bundle & web CLI."
)
@click.version_option(
    version=_version_banner(), prog_name="homodgcat", message="%(prog)s %(version)s"
)
@_common_options
def main() -> None:
    pass


@main.command(
    "check",
    short_help="Validate upstream sources, active schemas, and substitutions.",
    help=(
        "Read-only pre-build check verifying config/registry.json, local upstream repos in "
        "sources.json, Active Window schemas, and config/substitutions.json."
    ),
)
@_SOURCES_OPTION
@_WORKERS_OPTION
@click.option(
    "--only",
    "only_sections",
    multiple=True,
    metavar="SECTION",
    help="Run selected checks only (sources, schemas, substitutions; repeatable/comma-separated).",
)
@_common_options
@click.pass_context
def check_cmd(
    ctx: click.Context,
    sources_path: Path,
    workers: int | None,
    only_sections: tuple[str, ...],
) -> None:
    options = _init_options(ctx)
    selected = _parse_check_sections(ctx, only_sections)
    run_sources = "sources" in selected
    run_schemas = "schemas" in selected
    run_substitutions = "substitutions" in selected
    total_steps = int(run_sources) + int(run_schemas) + int(run_substitutions)
    step = 0
    reporter = _StageReporter(options)
    source_report: SourceCheckReport | None = None
    schema_report: SchemaCheckReport | None = None
    substitution_report: SubstitutionCheckReport | None = None
    with _guarded(options, reporter):
        _ensure_sources_exist(
            sources_path,
            command_label="check",
            validate_substitutions=run_substitutions,
        )
        if run_sources:
            step += 1
            reporter.on_stage(step, total_steps, "Checking data sources")
            source_report = check_sources(sources_path)
        if (run_schemas or run_substitutions) and (source_report is None or source_report.ok):
            with load_timeline(sources_path) as timeline:
                if run_schemas:
                    step += 1
                    reporter.on_stage(step, total_steps, "Resolving and validating active schemas")
                    schema_report = check_active_schemas(
                        timeline, include_diagnostics=options.verbose, max_workers=workers
                    )
                if run_substitutions:
                    step += 1
                    reporter.on_stage(step, total_steps, "Checking active substitutions")
                    substitution_report = check_active_substitutions(timeline)
    ok = (
        (source_report is None or source_report.ok)
        and (schema_report is None or schema_report.ok)
        and (substitution_report is None or substitution_report.ok)
    )
    reporter.finish(ok=ok)
    if options.as_json:
        _echo_json(
            {
                "ok": ok,
                "sources": source_report,
                "schemas": schema_report,
                "substitutions": substitution_report,
            }
        )
    else:
        rendered = fmt.format_check_report(
            source_report=source_report,
            schema_report=schema_report,
            substitution_report=substitution_report,
            sources_name=sources_path.name,
            verbose=options.verbose,
        )
        if rendered:
            click.echo(rendered)
    if not ok:
        raise click.exceptions.Exit(1)


@main.group(
    "build",
    cls=_JsonGroup,
    short_help="Build a data bundle or web frontend assets.",
    help="Build compiled data bundles (build bundle) or frontend web assets (build web).",
)
@_common_options
def build_group() -> None:
    pass


@build_group.command(
    "bundle",
    short_help="Compile self-contained data bundle (SQLite, Tantivy, schemas).",
    help=(
        "Compile upstream game data into a self-contained bundle directory "
        "(data.sqlite, tantivy/, schemas/, manifest.json)."
    ),
)
@_SOURCES_OPTION
@click.option(
    "-o",
    "--out",
    "out_dir",
    type=_DIR_PATH_TYPE,
    default=_DEFAULT_BUNDLE_DIR,
    show_default=True,
    help="Target bundle directory.",
)
@_WORKERS_OPTION
@_common_options
@click.pass_context
def build_bundle_cmd(
    ctx: click.Context,
    sources_path: Path,
    out_dir: Path,
    workers: int | None,
) -> None:
    options = _init_options(ctx)
    bundle_dir = out_dir.resolve()
    reporter = _StageReporter(options)
    captured_stats: list[tuple[list[models.VersionRow], models.BundleCounts]] = []
    with _guarded(options, reporter):
        _ensure_sources_exist(sources_path, command_label="build bundle")
        bundle_manifest = build_bundle(
            out_dir=bundle_dir,
            sources_path=sources_path,
            schemas_dir=None,
            schemas_out_dir=None,
            pack_path=None,
            workers=workers,
            on_stage=reporter.on_stage,
            on_stats=lambda versions, counts: captured_stats.append((versions, counts)),
        )
        manifest_sha256 = manifest.compute_file_sha256(bundle_dir / models.MANIFEST_FILENAME)
        versions, counts = (
            captured_stats[0]
            if captured_stats
            else read_sqlite_stats(bundle_dir / models.SQLITE_FILENAME)
        )
        report = manifest.build_bundle_inspect_report(
            bundle_dir,
            manifest=bundle_manifest,
            manifest_sha256=manifest_sha256,
            versions=versions,
            counts=counts,
            checksums_ok=True,
            checksum_errors=[],
        )
        pin_status, pinned_sha256 = _evaluate_pin_status(manifest_sha256)
    reporter.finish(ok=True)
    if options.as_json:
        _echo_json(
            fmt.serialize_bundle_report(
                report,
                ok=True,
                pin_status=pin_status,
                pinned_sha256=pinned_sha256,
                include_checksums=False,
                verbose=options.verbose,
            )
        )
        return
    click.echo(
        fmt.format_bundle_report(
            report,
            header="Built bundle",
            pin_status=pin_status,
            include_checksums=False,
            verbose=options.verbose,
        )
    )


@build_group.command(
    "web",
    short_help="Sync generated TS types and build frontend assets.",
    help=(
        "Sync generated TypeScript types, install missing web dependencies if needed, "
        "and build production frontend assets via Litestar Vite."
    ),
)
@click.option(
    "--asset-url",
    "asset_url",
    default=None,
    help="Override public static asset URL prefix (defaults to ASSET_URL or /static/).",
)
@_common_options
@click.pass_context
def build_web_cmd(ctx: click.Context, asset_url: str | None) -> None:
    options = _init_options(ctx)
    reporter = _StageReporter(options)
    with _guarded(options, reporter):
        reporter.on_stage(1, 1, "Building web assets")
        result = run_web_build(
            WebBuildOptions(
                asset_url=asset_url,
                quiet=options.quiet,
                verbose=options.verbose,
                capture_output=options.as_json,
            )
        )
    reporter.finish(ok=True)
    if options.as_json:
        _echo_json(
            {
                "ok": True,
                "assets_dir": result.assets_dir,
                "manifest_path": result.manifest_path,
                "types_path": result.types_path,
                "types_updated": result.types_updated,
                "installed_deps": result.installed_deps,
                "entry_count": result.entry_count,
                "asset_count": result.asset_count,
                "total_size_bytes": result.total_size_bytes,
            }
        )
        return
    types_state = "updated" if result.types_updated else "unchanged"
    click.echo(
        f"Built web assets at {result.assets_dir}\n"
        f"  manifest: {result.manifest_path} ({result.entry_count} entries)\n"
        f"  files:    {result.asset_count} ({fmt.format_bytes(result.total_size_bytes)})\n"
        f"  types:    {types_state}"
    )


@main.command(
    "pack",
    short_help="Pack a compiled bundle directory into a .tar.zst archive.",
    help=(
        "Pack a compiled bundle directory into a deterministic .tar.zst archive. "
        "BUNDLE defaults to dist/bundle or HOMODGCAT_BUNDLE; ARCHIVE defaults to <BUNDLE>.tar.zst."
    ),
)
@click.argument(
    "bundle_dir",
    metavar="[BUNDLE]",
    type=_DIR_PATH_TYPE,
    default=_DEFAULT_BUNDLE_DIR,
    envvar="HOMODGCAT_BUNDLE",
    required=False,
)
@click.argument(
    "archive_path",
    metavar="[ARCHIVE]",
    type=_FILE_PATH_TYPE,
    default=None,
    required=False,
)
@_WORKERS_OPTION
@click.option(
    "--level",
    type=click.IntRange(1, 22),
    default=9,
    show_default=True,
    help="Zstandard compression level.",
)
@click.option(
    "--verify",
    "verify_checksums",
    is_flag=True,
    help="Verify bundle file SHA-256 checksums before packing.",
)
@_common_options
@click.pass_context
def pack_cmd(
    ctx: click.Context,
    bundle_dir: Path,
    archive_path: Path | None,
    workers: int | None,
    level: int,
    verify_checksums: bool,
) -> None:
    options = _init_options(ctx)
    resolved_bundle = bundle_dir.resolve()
    target_archive = (
        resolved_bundle.parent / f"{resolved_bundle.name}.tar.zst"
        if archive_path is None
        else archive_path.resolve()
    )
    reporter = _StageReporter(options)
    with _guarded(options, reporter):
        reporter.on_stage(1, 1, "Packing .tar.zst archive")
        packed_path = archive.pack_bundle(
            resolved_bundle,
            target_archive,
            level=level,
            nb_workers=workers,
            verify_checksums=verify_checksums,
        )
        bundle_manifest, manifest_sha256 = manifest.read_manifest_with_sha256(resolved_bundle)
        archive_size = packed_path.stat().st_size
        schema_files = manifest.manifest_schema_files(bundle_manifest)
        pin_status, pinned_sha256 = _evaluate_pin_status(manifest_sha256)
    reporter.finish(ok=True)
    if options.as_json:
        _echo_json(
            {
                "ok": True,
                "bundle_dir": str(resolved_bundle),
                "archive_path": str(packed_path),
                "archive_size_bytes": archive_size,
                "manifest_sha256": manifest_sha256,
                "pin_status": pin_status,
                "pinned_sha256": pinned_sha256,
                "file_count": len(bundle_manifest.sha256),
                "schema_files": schema_files,
            }
        )
        return
    click.echo(
        f"Packed archive at {packed_path}\n"
        f"  bundle:          {resolved_bundle}\n"
        f"  manifest_sha256: {manifest_sha256} (pin: {pin_status})\n"
        f"  size:            {fmt.format_bytes(archive_size)} ({len(bundle_manifest.sha256)} files)"
    )


@main.command(
    "unpack",
    short_help="Unpack and verify a .tar.zst bundle archive.",
    help=(
        "Unpack a .tar.zst bundle archive into DEST (defaults to dist/bundle), "
        "verifying config/manifest.sha256 (unless --no-pin) and file SHA-256 checksums."
    ),
)
@click.argument("archive_path", metavar="ARCHIVE", type=_FILE_PATH_TYPE)
@click.argument(
    "target_dir",
    metavar="[DEST]",
    type=_DIR_PATH_TYPE,
    default=_DEFAULT_BUNDLE_DIR,
    required=False,
)
@click.option("--overwrite", is_flag=True, help="Replace DEST if it already exists.")
@click.option(
    "--no-pin",
    "no_pin",
    is_flag=True,
    help="Skip config/manifest.sha256 pin verification.",
)
@_MANIFEST_SHA256_OPTION
@_common_options
@click.pass_context
def unpack_cmd(
    ctx: click.Context,
    archive_path: Path,
    target_dir: Path,
    overwrite: bool,
    no_pin: bool,
    expected_manifest_sha256: str | None,
) -> None:
    options = _init_options(ctx)
    reporter = _StageReporter(options)
    with _guarded(options, reporter):
        effective_pin = _resolve_default_pin(
            ctx, no_pin=no_pin, expected_manifest_sha256=expected_manifest_sha256
        )
        reporter.on_stage(1, 1, "Unpacking and verifying archive")
        extracted_dir = archive.unpack_bundle(
            archive_path,
            target_dir,
            overwrite=overwrite,
            expected_manifest_sha256=effective_pin,
        )
        report = manifest.inspect_bundle(
            extracted_dir,
            verify_checksums=False,
            include_counts=False,
            expected_manifest_sha256=effective_pin,
        )
    reporter.finish(ok=True)
    bundle_manifest = report.manifest
    pin_enforced = effective_pin is not None
    if options.as_json:
        _echo_json(
            {
                "ok": True,
                "archive_path": str(archive_path.resolve()),
                "target_dir": str(extracted_dir),
                "manifest_sha256": report.manifest_sha256,
                "pin_enforced": pin_enforced,
                "latest_rel": bundle_manifest.latest_rel,
                "latest_beta": bundle_manifest.latest_beta,
                "schema_files": report.schema_files,
                "files_verified": len(bundle_manifest.sha256),
                "total_size_bytes": report.total_size_bytes,
            }
        )
        return
    formatted_size = fmt.format_bytes(report.total_size_bytes)
    pin_note = "" if pin_enforced else " (unpinned)"
    click.echo(
        f"Unpacked bundle to {extracted_dir}\n"
        f"  manifest_sha256: {report.manifest_sha256}{pin_note}\n"
        f"  versions:        latest_rel={bundle_manifest.latest_rel or '-'}, "
        f"latest_beta={bundle_manifest.latest_beta or '-'}\n"
        f"  size:            {formatted_size} ({len(bundle_manifest.sha256)} files verified)"
    )


@main.command(
    "fetch",
    short_help="Download, verify, and unpack the official pre-built bundle.",
    help=(
        "Download the official .tar.zst bundle, verify config/manifest.sha256 "
        "(unless --no-pin) and file SHA-256 checksums, and unpack into DEST "
        "(defaults to dist/bundle). Skips downloading if DEST already matches the pin."
    ),
)
@click.argument(
    "target_dir",
    metavar="[DEST]",
    type=_DIR_PATH_TYPE,
    default=_DEFAULT_BUNDLE_DIR,
    required=False,
)
@click.option(
    "--url",
    "bundle_url",
    default=models.DEFAULT_BUNDLE_URL,
    show_default=True,
    envvar="HOMODGCAT_BUNDLE_URL",
    show_envvar=True,
    help="Bundle archive download URL.",
)
@click.option("--overwrite", is_flag=True, help="Replace DEST if it contains a different bundle.")
@click.option("--force", is_flag=True, help="Re-download even if DEST already matches the pin.")
@click.option(
    "--keep-archive",
    "keep_archive_path",
    type=_FILE_PATH_TYPE,
    default=None,
    help="Save the verified .tar.zst archive to this path after unpacking.",
)
@click.option(
    "--no-pin",
    "no_pin",
    is_flag=True,
    help="Skip config/manifest.sha256 pin verification.",
)
@_MANIFEST_SHA256_OPTION
@_common_options
@click.pass_context
def fetch_cmd(
    ctx: click.Context,
    target_dir: Path,
    bundle_url: str,
    overwrite: bool,
    force: bool,
    keep_archive_path: Path | None,
    no_pin: bool,
    expected_manifest_sha256: str | None,
) -> None:
    options = _init_options(ctx)
    reporter = _StageReporter(options)
    progress = _DownloadProgressReporter(options)
    with _guarded(options, reporter):
        effective_pin = _resolve_default_pin(
            ctx, no_pin=no_pin, expected_manifest_sha256=expected_manifest_sha256
        )
        result = fetch.fetch_bundle(
            target_dir,
            url=bundle_url,
            expected_manifest_sha256=effective_pin,
            overwrite=overwrite,
            force=force,
            keep_archive_path=keep_archive_path,
            on_download_start=lambda: reporter.on_stage(1, 1, f"Fetching bundle from {bundle_url}"),
            on_progress=progress.on_progress,
        )
    reporter.finish(ok=True)
    pin_enforced = effective_pin is not None
    if options.as_json:
        _echo_json(
            {
                "ok": True,
                "url": result.url,
                "target_dir": result.target_dir,
                "manifest_sha256": result.manifest_sha256,
                "pin_enforced": pin_enforced,
                "latest_rel": result.latest_rel,
                "latest_beta": result.latest_beta,
                "schema_files": result.schema_files,
                "files_verified": result.files_verified,
                "total_size_bytes": result.total_size_bytes,
                "downloaded": result.downloaded,
                "archive_path": result.archive_path,
                "archive_size_bytes": result.archive_size_bytes,
            }
        )
        return
    header = "Fetched bundle to" if result.downloaded else "Bundle already up to date at"
    pin_note = "" if pin_enforced else " (unpinned)"
    lines = [
        f"{header} {result.target_dir}",
        f"  manifest_sha256: {result.manifest_sha256}{pin_note}",
        (
            f"  versions:        latest_rel={result.latest_rel or '-'}, "
            f"latest_beta={result.latest_beta or '-'}"
        ),
        (
            f"  size:            {fmt.format_bytes(result.total_size_bytes)} "
            f"({result.files_verified} files verified)"
        ),
    ]
    if result.archive_path is not None and result.archive_size_bytes is not None:
        arc_size = fmt.format_bytes(result.archive_size_bytes)
        lines.append(f"  archive:         {result.archive_path} ({arc_size})")
    click.echo("\n".join(lines))


@main.command(
    "inspect",
    short_help="Inspect and verify a bundle directory or .tar.zst archive.",
    help=(
        "Inspect and verify a compiled bundle directory or .tar.zst archive. "
        "BUNDLE defaults to dist/bundle or HOMODGCAT_BUNDLE. Reports pin status against "
        "config/manifest.sha256 and enforces it when --pin or --manifest-sha256 is set."
    ),
)
@click.argument(
    "bundle_path",
    metavar="[BUNDLE]",
    type=_PATH_TYPE,
    default=_DEFAULT_BUNDLE_DIR,
    envvar="HOMODGCAT_BUNDLE",
    required=False,
)
@click.option(
    "--no-verify",
    is_flag=True,
    help="Skip data-file SHA-256 verification (manifest pin still enforced if requested).",
)
@click.option(
    "--pin",
    "require_pin",
    is_flag=True,
    help="Require manifest SHA-256 to match config/manifest.sha256.",
)
@_MANIFEST_SHA256_OPTION
@_common_options
@click.pass_context
def inspect_cmd(
    ctx: click.Context,
    bundle_path: Path,
    no_verify: bool,
    require_pin: bool,
    expected_manifest_sha256: str | None,
) -> None:
    options = _init_options(ctx)
    arc_report: models.ArchiveInspectReport | None = None
    report: models.BundleInspectReport | None = None
    pin_status: fmt.PinStatus = "unpinned"
    pinned_sha256: str | None = None
    with _guarded(options):
        effective_pin = _resolve_opt_in_pin(
            ctx,
            require_pin=require_pin,
            expected_manifest_sha256=expected_manifest_sha256,
            allow_env_override=False,
        )
        if not bundle_path.exists():
            raise FileNotFoundError(f"Bundle or archive not found: {bundle_path}")
        if bundle_path.is_file():
            arc_report = archive.inspect_archive(
                bundle_path,
                verify_checksums=not no_verify,
                expected_manifest_sha256=effective_pin,
            )
            pin_status, pinned_sha256 = _evaluate_pin_status(arc_report.manifest_sha256)
        else:
            report = manifest.inspect_bundle(
                bundle_path,
                verify_checksums=not no_verify,
                expected_manifest_sha256=effective_pin,
            )
            pin_status, pinned_sha256 = _evaluate_pin_status(report.manifest_sha256)
    if arc_report is not None:
        ok = arc_report.checksums_ok is not False
        if options.as_json:
            _echo_json(
                fmt.serialize_archive_report(
                    arc_report,
                    ok=ok,
                    pin_status=pin_status,
                    pinned_sha256=pinned_sha256,
                    verbose=options.verbose,
                )
            )
        else:
            click.echo(fmt.format_archive_report(arc_report, pin_status=pin_status))
        if not ok:
            raise click.exceptions.Exit(1)
        return
    assert report is not None
    ok = report.checksums_ok is not False
    if options.as_json:
        _echo_json(
            fmt.serialize_bundle_report(
                report,
                ok=ok,
                pin_status=pin_status,
                pinned_sha256=pinned_sha256,
                include_checksums=True,
                verbose=options.verbose,
            )
        )
    else:
        click.echo(
            fmt.format_bundle_report(
                report,
                header="Bundle",
                pin_status=pin_status,
                include_checksums=True,
                verbose=options.verbose,
            )
        )
    if not ok:
        raise click.exceptions.Exit(1)


@main.command(
    "pin",
    short_help="Write config/manifest.sha256 from a bundle or archive.",
    help=(
        "Compute the SHA-256 digest of manifest.json from a compiled bundle directory or "
        ".tar.zst archive and write it atomically to config/manifest.sha256. "
        "BUNDLE defaults to dist/bundle or HOMODGCAT_BUNDLE."
    ),
)
@click.argument(
    "bundle_path",
    metavar="[BUNDLE]",
    type=_PATH_TYPE,
    default=_DEFAULT_BUNDLE_DIR,
    envvar="HOMODGCAT_BUNDLE",
    required=False,
)
@click.option(
    "-o",
    "--out",
    "pin_out_path",
    type=_FILE_PATH_TYPE,
    default=None,
    help="Pin file path to write (defaults to config/manifest.sha256).",
)
@click.option(
    "--verify",
    "verify_checksums",
    is_flag=True,
    help="Verify bundle file SHA-256 checksums before writing the pin.",
)
@_common_options
@click.pass_context
def pin_cmd(
    ctx: click.Context,
    bundle_path: Path,
    pin_out_path: Path | None,
    verify_checksums: bool,
) -> None:
    options = _init_options(ctx)
    resolved_target = bundle_path.resolve()
    resolved_pin = (
        _default_pin_out_path().resolve() if pin_out_path is None else pin_out_path.resolve()
    )
    with _guarded(options):
        if not resolved_target.exists():
            raise FileNotFoundError(f"Bundle or archive not found: {resolved_target}")
        if resolved_target.is_file():
            arc_report = archive.inspect_archive(
                resolved_target,
                verify_checksums=verify_checksums,
            )
            if arc_report.checksums_ok is False:
                err_text = "; ".join(arc_report.checksum_errors[:5])
                raise ValueError(f"Bundle checksum verification failed: {err_text}")
            manifest_sha256 = arc_report.manifest_sha256
        else:
            bundle_report = manifest.inspect_bundle(
                resolved_target,
                verify_checksums=verify_checksums,
                include_counts=False,
            )
            if bundle_report.checksums_ok is False:
                err_text = "; ".join(bundle_report.checksum_errors[:5])
                raise ValueError(f"Bundle checksum verification failed: {err_text}")
            manifest_sha256 = bundle_report.manifest_sha256
        previous_sha256: str | None = None
        if resolved_pin.is_file():
            try:
                previous_sha256 = load_manifest_pin(resolved_pin)
            except ConfigError:
                previous_sha256 = None
        write_manifest_pin(manifest_sha256, resolved_pin)
        changed = previous_sha256 != manifest_sha256
    if options.as_json:
        _echo_json(
            {
                "ok": True,
                "source": str(resolved_target),
                "pin_path": str(resolved_pin),
                "manifest_sha256": manifest_sha256,
                "previous_sha256": previous_sha256,
                "changed": changed,
            }
        )
        return
    status = "updated" if changed else "unchanged"
    click.echo(
        f"Pinned {resolved_pin} ({status})\n"
        f"  source:          {resolved_target}\n"
        f"  manifest_sha256: {manifest_sha256}"
    )


@main.command(
    "serve",
    short_help="Start the production/built-assets web server.",
    help=(
        "Start the Litestar + Granian web server for a compiled bundle and built web assets. "
        "BUNDLE defaults to dist/bundle or HOMODGCAT_BUNDLE. Pass --pin to enforce "
        "config/manifest.sha256 (recommended for production)."
    ),
)
@click.argument(
    "bundle_dir",
    metavar="[BUNDLE]",
    type=_DIR_PATH_TYPE,
    default=_DEFAULT_BUNDLE_DIR,
    envvar="HOMODGCAT_BUNDLE",
    required=False,
)
@click.option(
    "--host",
    default="127.0.0.1",
    show_default=True,
    envvar="HOMODGCAT_HOST",
    show_envvar=True,
    help="Bind address.",
)
@click.option(
    "-p",
    "--port",
    type=click.IntRange(1, 65535),
    default=8000,
    show_default=True,
    envvar="HOMODGCAT_PORT",
    show_envvar=True,
    help="Bind port.",
)
@click.option(
    "-w",
    "--workers",
    type=click.IntRange(min=1),
    default=1,
    show_default=True,
    envvar="HOMODGCAT_WEB_WORKERS",
    show_envvar=True,
    help="Number of Granian worker processes.",
)
@click.option(
    "--pin",
    "require_pin",
    is_flag=True,
    envvar="HOMODGCAT_REQUIRE_PIN",
    show_envvar=True,
    help="Require bundle manifest SHA-256 to match config/manifest.sha256.",
)
@click.option(
    "--verify-checksums",
    is_flag=True,
    envvar="HOMODGCAT_VERIFY_CHECKSUMS",
    show_envvar=True,
    help="Verify bundle file SHA-256 checksums on startup.",
)
@_MANIFEST_SHA256_OPTION
@_VOICE_URL_OPTION
@_VOICE_DIR_OPTION
@_common_options(json_help="Output structured JSON for startup errors and server logs.")
@click.pass_context
def serve_cmd(
    ctx: click.Context,
    bundle_dir: Path,
    host: str,
    port: int,
    workers: int,
    require_pin: bool,
    verify_checksums: bool,
    expected_manifest_sha256: str | None,
    voice_url: str | None,
    voice_dir: Path | None,
) -> None:
    options = _init_options(ctx)
    resolved_bundle = bundle_dir.resolve()
    log_level = "DEBUG" if options.verbose else "ERROR" if options.quiet else None
    log_json = True if options.as_json else None
    with _guarded(options):
        resolved_voice_url, resolved_voice_dir = _resolve_voice_options(
            ctx,
            voice_url=voice_url,
            voice_dir=voice_dir,
        )
        effective_pin = _resolve_opt_in_pin(
            ctx,
            require_pin=require_pin,
            expected_manifest_sha256=expected_manifest_sha256,
            allow_env_override=True,
        )
        manifest.read_manifest_with_sha256(
            resolved_bundle,
            expected_manifest_sha256=effective_pin,
        )
        run_web_server(
            ServeOptions(
                bundle_dir=resolved_bundle,
                host=host,
                port=port,
                workers=workers,
                manifest_sha256=effective_pin,
                require_pin=require_pin,
                verify_checksums=verify_checksums,
                log_level=log_level,
                log_json=log_json,
                voice_url=resolved_voice_url,
                voice_dir=resolved_voice_dir,
            )
        )


@main.command(
    "dev",
    short_help="Start the local dev server (Vite HMR + Python reload).",
    help=(
        "Start the single-worker development server with Vite HMR and scoped Python auto-reload. "
        "BUNDLE defaults to dist/bundle or HOMODGCAT_BUNDLE. Automatically syncs generated "
        "TypeScript types and installs missing web/node_modules."
    ),
)
@click.argument(
    "bundle_dir",
    metavar="[BUNDLE]",
    type=_DIR_PATH_TYPE,
    default=_DEFAULT_BUNDLE_DIR,
    envvar="HOMODGCAT_BUNDLE",
    required=False,
)
@click.option(
    "--host",
    default="127.0.0.1",
    show_default=True,
    envvar="HOMODGCAT_HOST",
    show_envvar=True,
    help="Bind address.",
)
@click.option(
    "-p",
    "--port",
    type=click.IntRange(1, 65535),
    default=8000,
    show_default=True,
    envvar="HOMODGCAT_PORT",
    show_envvar=True,
    help="Bind port.",
)
@click.option(
    "--vite-port",
    type=click.IntRange(1, 65535),
    default=None,
    envvar="VITE_PORT",
    show_envvar=True,
    help="Vite HMR dev server port (defaults to auto-selected free port).",
)
@click.option(
    "--reload/--no-reload",
    "reload",
    default=True,
    show_default=True,
    help="Auto-reload Python backend on changes under src/homodgcat and web/templates.",
)
@click.option(
    "--verify-checksums",
    is_flag=True,
    envvar="HOMODGCAT_VERIFY_CHECKSUMS",
    show_envvar=True,
    help="Verify bundle file SHA-256 checksums on startup.",
)
@_MANIFEST_SHA256_OPTION
@_VOICE_URL_OPTION
@_VOICE_DIR_OPTION
@_common_options(json_help="Output structured JSON for startup errors and server logs.")
@click.pass_context
def dev_cmd(
    ctx: click.Context,
    bundle_dir: Path,
    host: str,
    port: int,
    vite_port: int | None,
    reload: bool,
    verify_checksums: bool,
    expected_manifest_sha256: str | None,
    voice_url: str | None,
    voice_dir: Path | None,
) -> None:
    options = _init_options(ctx)
    resolved_bundle = bundle_dir.resolve()
    log_level = "DEBUG" if options.verbose else "ERROR" if options.quiet else None
    log_json = True if options.as_json else None
    with _guarded(options):
        resolved_voice_url, resolved_voice_dir = _resolve_voice_options(
            ctx,
            voice_url=voice_url,
            voice_dir=voice_dir,
        )
        manifest.read_manifest_with_sha256(
            resolved_bundle,
            expected_manifest_sha256=expected_manifest_sha256,
        )
        run_dev_server(
            DevOptions(
                bundle_dir=resolved_bundle,
                host=host,
                port=port,
                vite_port=vite_port,
                reload=reload,
                manifest_sha256=expected_manifest_sha256,
                verify_checksums=verify_checksums,
                log_level=log_level,
                log_json=log_json,
                voice_url=resolved_voice_url,
                voice_dir=resolved_voice_dir,
            )
        )
