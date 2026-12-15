from __future__ import annotations

import logging
import os
import sqlite3
import tarfile
import time
from collections.abc import Callable, Generator, Mapping
from compression import zstd
from contextlib import contextmanager
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import Protocol, overload, override

import click
import msgspec
from click.core import ParameterSource

from homodgcat.bundle import archive, manifest, models
from homodgcat.bundle.manifest import read_sqlite_stats
from homodgcat.config.models import DEFAULT_SOURCES_PATH
from homodgcat.core.logging import configure_logging
from homodgcat.core.types import Channel
from homodgcat.pipeline.builder import build_bundle
from homodgcat.pipeline.checks import SubstitutionCheckReport, check_active_substitutions
from homodgcat.schemas.models import SchemaCheckReport
from homodgcat.schemas.resolver import check_active_schemas
from homodgcat.sources.checker import SourceCheckReport, check_sources
from homodgcat.sources.timeline import load_timeline
from homodgcat.web.runner import ServeOptions, run_web_server
from homodgcat.web.settings import default_project_root, resolve_manifest_pin

_JSON_ENCODER = msgspec.json.Encoder(order="deterministic")
_FILE_PATH_TYPE = click.Path(dir_okay=False, path_type=Path)
_DIR_PATH_TYPE = click.Path(file_okay=False, path_type=Path)
_PATH_TYPE = click.Path(path_type=Path)
_HANDLED_ERRORS = (
    EOFError,
    OSError,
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
        want_json = "--json" in (args[: args.index("--")] if "--" in args else args)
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


def _format_bytes(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB"):
        if value < 1024.0:
            return f"{value:.2f} {unit}" if unit != "B" else f"{size:,} B"
        value /= 1024.0
    return f"{value:.2f} GiB"


def _format_counts(counts: Mapping[str, int]) -> str:
    return ", ".join(f"{key}={value:,}" for key, value in counts.items())


def _format_nested_counts(nested: Mapping[str, Mapping[str, Mapping[str, int]]]) -> list[str]:
    return [
        f"{channel}: "
        + "; ".join(
            f"{locale}({_format_counts(dict(sorted(counts.items())))})"
            for locale, counts in by_locale.items()
        )
        for channel, by_locale in nested.items()
    ]


def _version_banner() -> str:
    try:
        return metadata.version("homodgcat")
    except metadata.PackageNotFoundError:
        return "0.0.0"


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


@click.group(
    cls=_JsonGroup, help="homodgcat — Genshin Impact localized text pipeline, bundle & web CLI."
)
@click.version_option(
    version=_version_banner(), prog_name="homodgcat", message="%(prog)s %(version)s"
)
@_common_options
def main() -> None:
    pass


def _serialize_manifest(bundle_manifest: models.Manifest, *, verbose: bool) -> object:
    if verbose:
        return bundle_manifest
    return {
        "built_at_utc": bundle_manifest.built_at_utc,
        "latest_rel": bundle_manifest.latest_rel,
        "previous_rel": bundle_manifest.previous_rel,
        "latest_beta": bundle_manifest.latest_beta,
        "previous_beta_base": bundle_manifest.previous_beta_base,
        "effective_latest": bundle_manifest.effective_latest,
        "file_count": len(bundle_manifest.sha256),
    }


def _format_effective_latest(bundle_manifest: models.Manifest) -> list[str]:
    lines: list[str] = []
    for label, channel_versions in (
        ("effective_latest.rel: ", bundle_manifest.effective_latest.rel),
        ("effective_latest.beta:", bundle_manifest.effective_latest.beta),
    ):
        if channel_versions is not None:
            lines.append(
                f"  {label} textmap={channel_versions.textmap or '-'} "
                f"readable={channel_versions.readable or '-'} "
                f"subtitle={channel_versions.subtitle or '-'} "
                f"dialogue={channel_versions.dialogue or '-'}"
            )
    return lines


def _format_dialogue_counts(
    dialogue_by_channel: Mapping[Channel, models.DialogueCounts] | None,
    *,
    detailed: bool,
) -> list[str]:
    if not dialogue_by_channel:
        return []
    lines: list[str] = []
    for channel, dialogue_counts in dialogue_by_channel.items():
        label = f"  dialogue.{channel.lower()}:".ljust(19)
        redacted_part = (
            f", redacted_collections={dialogue_counts.redacted_collections:,}, "
            f"redacted_lines={dialogue_counts.redacted_lines:,}"
            if dialogue_counts.redacted_collections or dialogue_counts.redacted_lines
            else ""
        )
        if detailed:
            lines.append(
                f"{label}collections={dialogue_counts.collections:,}, "
                f"chapters={dialogue_counts.chapters:,}, "
                f"quests={dialogue_counts.quests:,}, subquests={dialogue_counts.subquests:,}, "
                f"subtitles={dialogue_counts.quest_subtitles:,}, "
                f"conversations={dialogue_counts.conversations:,}, "
                f"lines={dialogue_counts.lines:,}, speakers={dialogue_counts.speakers:,}, "
                f"activities={dialogue_counts.activities:,}, "
                f"changelog_collections={dialogue_counts.changelog_collections:,}, "
                f"changelog_speakers={dialogue_counts.changelog_speakers:,}"
                f"{redacted_part}"
            )
            if dialogue_counts.collections_by_kind:
                lines.append(
                    f"    by_kind:       {_format_counts(dialogue_counts.collections_by_kind)}"
                )
        else:
            lines.append(
                f"{label}collections={dialogue_counts.collections:,}, "
                f"chapters={dialogue_counts.chapters:,}, quests={dialogue_counts.quests:,}, "
                f"subtitles={dialogue_counts.quest_subtitles:,}, "
                f"conversations={dialogue_counts.conversations:,}, "
                f"lines={dialogue_counts.lines:,}, speakers={dialogue_counts.speakers:,}, "
                f"activities={dialogue_counts.activities:,}, "
                f"changelog_collections={dialogue_counts.changelog_collections:,}"
                f"{redacted_part}"
            )
    return lines


@main.command(
    "check",
    short_help="Verify sources, active schemas, and substitutions.",
    help=(
        "Verify configured data sources against config/registry.json, "
        "resolve/validate active-window schemas, and check config/substitutions.json."
    ),
)
@_SOURCES_OPTION
@_WORKERS_OPTION
@click.option("--sources-only", is_flag=True, help="Only verify data sources.")
@click.option("--schemas-only", is_flag=True, help="Only validate active schemas.")
@_common_options
@click.pass_context
def check_cmd(
    ctx: click.Context,
    sources_path: Path,
    workers: int | None,
    sources_only: bool,
    schemas_only: bool,
) -> None:
    options = _init_options(ctx)
    if sources_only and schemas_only:
        raise click.UsageError(
            "Options --sources-only and --schemas-only are mutually exclusive.", ctx=ctx
        )
    run_sources = not schemas_only
    run_schemas = not sources_only
    run_substitutions = not sources_only and not schemas_only
    total_steps = int(run_sources) + int(run_schemas) + int(run_substitutions)
    step = 0
    reporter = _StageReporter(options)
    source_report: SourceCheckReport | None = None
    schema_report: SchemaCheckReport | None = None
    substitution_report: SubstitutionCheckReport | None = None
    with _guarded(options, reporter):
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
        lines: list[str] = []
        if source_report:
            for source in source_report.sources:
                lines.append(
                    f"[{'OK' if source.ok else 'FAIL'}] {source.id} "
                    f"({source.kind}, {source.channel}) "
                    f"mapped={source.mapped_count} latest={source.latest_mapped_version or '-'}"
                )
                lines.extend(f"  ERROR: {error}" for error in source.errors)
                if unmapped := source.unmapped_commits:
                    shown = unmapped if options.verbose else unmapped[:5]
                    lines.append(f"  WARNING: {len(unmapped)} newer unmapped commit(s) on HEAD:")
                    for commit in shown:
                        changed_tag = (
                            f" [changed: {', '.join(commit.dirs_changed)}]"
                            if commit.dirs_changed
                            else ""
                        )
                        lines.append(
                            f"    {commit.sha} {commit.date} {commit.subject}{changed_tag}"
                        )
                    if (remaining := len(unmapped) - len(shown)) > 0:
                        lines.append(
                            f"    ... and {remaining} more (re-run with -v or --json for full list)"
                        )
            lines.extend(
                f"[SKIP] {source_id} (not configured or disabled in {sources_path.name})"
                for source_id in source_report.unconfigured
            )
        if schema_report:
            for snapshot in schema_report.snapshots:
                tier_summary = _format_counts(snapshot.tiers)
                detail = (
                    f"{snapshot.tables} tables, {snapshot.fields} fields"
                    f"{f' ({tier_summary})' if tier_summary else ''}"
                    if snapshot.ok
                    else (snapshot.error or "unknown schema error")
                )
                lines.append(
                    f"[{'OK' if snapshot.ok else 'FAIL'}] schema {snapshot.snapshot_version} "
                    f"(mapping {snapshot.mapping_version}): {detail}"
                )
        if substitution_report:
            checked_desc = ", ".join(substitution_report.checked_versions)
            if substitution_report.ok:
                lines.append(f"[OK] substitutions ({checked_desc}): 0 unmapped REALNAME IDs")
            else:
                lines.append(
                    f"[FAIL] substitutions ({checked_desc}): "
                    f"{len(substitution_report.unmapped_realnames)} unmapped REALNAME ID(s)"
                )
                for item in substitution_report.unmapped_realnames:
                    lines.append(f"  REALNAME ID {item.id}: {item.count} occurrence(s)")
                    for sample in item.samples:
                        lines.append(
                            f"    [{sample.version} {sample.locale} {sample.source} {sample.key}] "
                            f"{sample.text}"
                        )
        if lines:
            click.echo("\n".join(lines))
    if not ok:
        raise click.exceptions.Exit(1)


@main.command(
    "build",
    short_help="Build bundle, .tar.zst archive, and schema artifacts.",
    help=(
        "Build the compiled bundle (data.sqlite, tantivy/, manifest.json), "
        "a .tar.zst archive, and resolved schema artifacts."
    ),
)
@_SOURCES_OPTION
@click.option(
    "-o",
    "--out",
    "out_dir",
    type=_DIR_PATH_TYPE,
    default=Path("dist"),
    show_default=True,
    help="Output directory (writes bundle/, bundle.tar.zst, schemas/).",
)
@_WORKERS_OPTION
@_common_options
@click.pass_context
def build_cmd(ctx: click.Context, sources_path: Path, out_dir: Path, workers: int | None) -> None:
    options = _init_options(ctx)
    root = out_dir.resolve()
    bundle_dir = root / "bundle"
    archive_path = root / "bundle.tar.zst"
    schemas_dir = root / "schemas"
    reporter = _StageReporter(options)
    captured_stats: list[tuple[list[models.VersionRow], models.BundleCounts]] = []
    with _guarded(options, reporter):
        bundle_manifest = build_bundle(
            out_dir=bundle_dir,
            sources_path=sources_path,
            schemas_dir=None,
            schemas_out_dir=schemas_dir,
            pack_path=archive_path,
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
    reporter.finish(ok=True)
    schema_files = tuple(sorted(path.name for path in schemas_dir.glob("*.json")))
    archive_size = archive_path.stat().st_size if archive_path.is_file() else 0
    if options.as_json:
        payload: dict[str, object] = {
            "ok": True,
            "out_dir": str(root),
            "bundle_dir": str(bundle_dir),
            "archive_path": str(archive_path),
            "archive_size_bytes": archive_size,
            "schemas_dir": str(schemas_dir),
            "schema_files": schema_files,
            "manifest_sha256": manifest_sha256,
            "manifest": _serialize_manifest(bundle_manifest, verbose=options.verbose),
            "counts": counts,
        }
        if options.verbose:
            payload["versions"] = versions
        _echo_json(payload)
        return
    lines = [
        f"Built output at {root}",
        f"  bundle:          {bundle_dir}",
        f"  archive:         {archive_path} ({_format_bytes(archive_size)})",
        (
            f"  schemas:         {schemas_dir} "
            f"({len(schema_files)} file{'s' if len(schema_files) != 1 else ''})"
        ),
        f"  manifest_sha256: {manifest_sha256}",
        (
            f"  versions:        {counts.versions} ("
            f"latest_rel={bundle_manifest.latest_rel or '-'}, "
            f"latest_beta={bundle_manifest.latest_beta or '-'})"
        ),
        (
            f"  texts:           distinct={counts.distinct_texts:,}, "
            f"records={counts.text_records:,}, "
            f"readable_titles={counts.readable_titles:,}, excel_files={counts.excel_files:,}, "
            f"excel_refs={counts.text_excel_refs:,}"
        ),
    ]
    lines.extend(_format_dialogue_counts(counts.dialogue, detailed=False))
    click.echo("\n".join(lines))


@main.command(
    "inspect",
    short_help="Inspect and verify a bundle or .tar.zst archive.",
    help=(
        "Inspect and verify a compiled bundle directory or .tar.zst archive. "
        "BUNDLE defaults to dist/bundle or the HOMODGCAT_BUNDLE environment variable."
    ),
)
@click.argument(
    "bundle_path",
    metavar="[BUNDLE]",
    type=_PATH_TYPE,
    default=Path("dist/bundle"),
    envvar="HOMODGCAT_BUNDLE",
    required=False,
)
@click.option(
    "--no-verify",
    is_flag=True,
    help="Skip data-file SHA-256 verification (manifest_sha256 pin still enforced).",
)
@_MANIFEST_SHA256_OPTION
@_common_options
@click.pass_context
def inspect_cmd(
    ctx: click.Context,
    bundle_path: Path,
    no_verify: bool,
    expected_manifest_sha256: str | None,
) -> None:
    options = _init_options(ctx)
    arc_report: models.ArchiveInspectReport | None = None
    report: models.BundleInspectReport | None = None
    with _guarded(options):
        if bundle_path.is_file():
            arc_report = archive.inspect_archive(
                bundle_path,
                verify_checksums=not no_verify,
                expected_manifest_sha256=expected_manifest_sha256,
            )
        else:
            report = manifest.inspect_bundle(
                bundle_path,
                verify_checksums=not no_verify,
                expected_manifest_sha256=expected_manifest_sha256,
            )
    if arc_report is not None:
        ok = arc_report.checksums_ok is not False
        if options.as_json:
            _echo_json(
                {
                    "ok": ok,
                    "archive_path": arc_report.archive_path,
                    "manifest": _serialize_manifest(arc_report.manifest, verbose=options.verbose),
                    "manifest_sha256": arc_report.manifest_sha256,
                    "archive_size_bytes": arc_report.archive_size_bytes,
                    "checksums_ok": arc_report.checksums_ok,
                    "checksum_errors": arc_report.checksum_errors,
                }
            )
        else:
            bundle_manifest = arc_report.manifest
            checksum_status = (
                "skipped"
                if arc_report.checksums_ok is None
                else f"OK ({len(bundle_manifest.sha256)} files verified)"
                if arc_report.checksums_ok
                else "FAILED"
            )
            lines = [
                f"Archive: {arc_report.archive_path}",
                f"  manifest_sha256: {arc_report.manifest_sha256}",
                f"  built_at_utc:    {bundle_manifest.built_at_utc}",
                (
                    f"  versions:        "
                    f"(latest_rel={bundle_manifest.latest_rel or '-'}, "
                    f"previous_rel={bundle_manifest.previous_rel or '-'}, "
                    f"latest_beta={bundle_manifest.latest_beta or '-'}, "
                    f"previous_beta_base={bundle_manifest.previous_beta_base or '-'})"
                ),
                *_format_effective_latest(bundle_manifest),
                f"  size:            {_format_bytes(arc_report.archive_size_bytes)}",
                f"  checksums:       {checksum_status}",
                *(f"    - {error}" for error in arc_report.checksum_errors),
            ]
            click.echo("\n".join(lines))
        if not ok:
            raise click.exceptions.Exit(1)
        return
    assert report is not None
    ok = report.checksums_ok is not False
    if options.as_json:
        inspect_payload: dict[str, object] = {
            "ok": ok,
            "bundle_dir": report.bundle_dir,
            "manifest": _serialize_manifest(report.manifest, verbose=options.verbose),
            "manifest_sha256": report.manifest_sha256,
            "counts": report.counts,
            "total_size_bytes": report.total_size_bytes,
            "sqlite_size_bytes": report.sqlite_size_bytes,
            "tantivy_chs_size_bytes": report.tantivy_chs_size_bytes,
            "tantivy_en_size_bytes": report.tantivy_en_size_bytes,
            "checksums_ok": report.checksums_ok,
            "checksum_errors": report.checksum_errors,
        }
        if options.verbose:
            inspect_payload["versions"] = report.versions
        _echo_json(inspect_payload)
    else:
        bundle_manifest = report.manifest
        counts = report.counts
        checksum_status = (
            "skipped"
            if report.checksums_ok is None
            else f"OK ({len(bundle_manifest.sha256)} files verified)"
            if report.checksums_ok
            else "FAILED"
        )
        lines = [
            f"Bundle: {report.bundle_dir}",
            f"  manifest_sha256: {report.manifest_sha256}",
            f"  built_at_utc:    {bundle_manifest.built_at_utc}",
            (
                f"  versions:        {f'{counts.versions} ' if counts is not None else ''}"
                f"(latest_rel={bundle_manifest.latest_rel or '-'}, "
                f"previous_rel={bundle_manifest.previous_rel or '-'}, "
                f"latest_beta={bundle_manifest.latest_beta or '-'}, "
                f"previous_beta_base={bundle_manifest.previous_beta_base or '-'})"
            ),
            *_format_effective_latest(bundle_manifest),
        ]
        if counts is not None:
            locale_summary = _format_counts(counts.distinct_texts_by_locale)
            lines.append(
                f"  counts:          distinct_texts={counts.distinct_texts:,}"
                f"{f' ({locale_summary})' if locale_summary else ''}, "
                f"text_records={counts.text_records:,}, "
                f"readable_titles={counts.readable_titles:,}, "
                f"excel_files={counts.excel_files:,}, "
                f"text_excel_refs={counts.text_excel_refs:,}"
            )
            flat_changelog: dict[str, dict[str, dict[str, int]]] = {}
            for channel, by_locale in counts.changelog.items():
                for locale, by_source in by_locale.items():
                    totals: dict[str, int] = {}
                    for by_kind in by_source.values():
                        for change_kind, pair_counts in by_kind.items():
                            totals[change_kind] = totals.get(change_kind, 0) + pair_counts.keys
                    flat_changelog.setdefault(channel, {})[locale] = totals
            if changelog_parts := _format_nested_counts(flat_changelog):
                lines.append(f"  changelog:       {' | '.join(changelog_parts)}")
            if counts.excel_changelogs and (
                excel_parts := _format_nested_counts(counts.excel_changelogs)
            ):
                lines.append(f"  excel_changelogs: {' | '.join(excel_parts)}")
            lines.extend(_format_dialogue_counts(counts.dialogue, detailed=True))
        lines.append(
            f"  sizes:           total={_format_bytes(report.total_size_bytes)} "
            f"(sqlite={_format_bytes(report.sqlite_size_bytes)}, "
            f"tantivy_chs={_format_bytes(report.tantivy_chs_size_bytes)}, "
            f"tantivy_en={_format_bytes(report.tantivy_en_size_bytes)})"
        )
        lines.append(f"  checksums:       {checksum_status}")
        lines.extend(f"    - {error}" for error in report.checksum_errors)
        click.echo("\n".join(lines))
    if not ok:
        raise click.exceptions.Exit(1)


@main.command(
    "unpack",
    short_help="Unpack and verify a .tar.zst bundle archive.",
    help=(
        "Unpack a .tar.zst bundle archive into DEST and verify its manifest "
        "and file SHA-256 checksums."
    ),
)
@click.argument("archive_path", metavar="ARCHIVE", type=_FILE_PATH_TYPE)
@click.argument("target_dir", metavar="DEST", type=_DIR_PATH_TYPE)
@click.option("--overwrite", is_flag=True, help="Replace DEST if it already exists.")
@_MANIFEST_SHA256_OPTION
@_common_options
@click.pass_context
def unpack_cmd(
    ctx: click.Context,
    archive_path: Path,
    target_dir: Path,
    overwrite: bool,
    expected_manifest_sha256: str | None,
) -> None:
    options = _init_options(ctx)
    reporter = _StageReporter(options)
    with _guarded(options, reporter):
        reporter.on_stage(1, 1, "Unpacking and verifying archive")
        extracted_dir = archive.unpack_bundle(
            archive_path,
            target_dir,
            overwrite=overwrite,
            expected_manifest_sha256=expected_manifest_sha256,
        )
        report = manifest.inspect_bundle(
            extracted_dir,
            verify_checksums=False,
            include_counts=False,
            expected_manifest_sha256=expected_manifest_sha256,
        )
    reporter.finish(ok=True)
    bundle_manifest = report.manifest
    if options.as_json:
        _echo_json(
            {
                "ok": True,
                "archive_path": str(archive_path.resolve()),
                "target_dir": str(extracted_dir),
                "manifest_sha256": report.manifest_sha256,
                "latest_rel": bundle_manifest.latest_rel,
                "latest_beta": bundle_manifest.latest_beta,
                "files_verified": len(bundle_manifest.sha256),
                "total_size_bytes": report.total_size_bytes,
            }
        )
        return
    formatted_size = _format_bytes(report.total_size_bytes)
    click.echo(
        f"Unpacked bundle to {extracted_dir}\n"
        f"  manifest_sha256: {report.manifest_sha256}\n"
        f"  versions:        latest_rel={bundle_manifest.latest_rel or '-'}, "
        f"latest_beta={bundle_manifest.latest_beta or '-'}\n"
        f"  size:            {formatted_size} ({len(bundle_manifest.sha256)} files verified)"
    )


@main.command(
    "serve",
    short_help="Start the Litestar + Granian web server.",
    help=(
        "Start the Litestar + Granian web server for a compiled bundle. "
        "BUNDLE defaults to dist/bundle or the HOMODGCAT_BUNDLE environment variable."
    ),
)
@click.argument(
    "bundle_dir",
    metavar="[BUNDLE]",
    type=_DIR_PATH_TYPE,
    default=Path("dist/bundle"),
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
    "--dev",
    is_flag=True,
    help="Run with Vite HMR dev server, auto-reload, and human-readable logs.",
)
@click.option(
    "--reload/--no-reload",
    "reload",
    default=None,
    help="Override auto-reload (defaults to enabled with --dev).",
)
@click.option(
    "--no-pin",
    "allow_unpinned",
    is_flag=True,
    help="Bypass config/manifest.sha256 and HOMODGCAT_MANIFEST_SHA256 pin checks in non-dev mode.",
)
@click.option(
    "--verify-checksums",
    is_flag=True,
    help="Verify bundle file SHA-256 checksums on startup.",
)
@_MANIFEST_SHA256_OPTION
@_common_options(json_help="Output structured JSON for startup errors and server logs.")
@click.pass_context
def serve_cmd(
    ctx: click.Context,
    bundle_dir: Path,
    host: str,
    port: int,
    workers: int,
    dev: bool,
    reload: bool | None,
    allow_unpinned: bool,
    verify_checksums: bool,
    expected_manifest_sha256: str | None,
) -> None:
    options = _init_options(ctx)
    pin_source = ctx.get_parameter_source("expected_manifest_sha256")
    if allow_unpinned:
        if expected_manifest_sha256 is not None and pin_source == ParameterSource.COMMANDLINE:
            raise click.UsageError(
                "Options --no-pin and --manifest-sha256 are mutually exclusive.", ctx=ctx
            )
        expected_manifest_sha256 = None
    resolved_bundle = bundle_dir.resolve()
    log_level = "DEBUG" if options.verbose else "ERROR" if options.quiet else None
    log_json = True if options.as_json else None
    with _guarded(options):
        effective_pin = resolve_manifest_pin(
            default_project_root(),
            explicit_sha256=expected_manifest_sha256,
            dev_mode=dev,
            allow_unpinned=allow_unpinned,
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
                dev=dev,
                reload=reload,
                manifest_sha256=effective_pin,
                allow_unpinned=allow_unpinned,
                verify_checksums=verify_checksums,
                log_level=log_level,
                log_json=log_json,
            )
        )
