from __future__ import annotations

import logging
import os
import sqlite3
import tarfile
import time
from collections.abc import Callable, Generator, Iterable, Mapping
from compression import zstd
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from http.client import HTTPException
from importlib import metadata
from pathlib import Path
from typing import Literal, NoReturn, override

import click
import msgspec
from click.core import UNSET, ParameterSource
from litestar_vite.exceptions import LitestarViteError

from homodgcat.bundle import archive, fetch, manifest
from homodgcat.bundle import models as bm
from homodgcat.bundle.manifest import read_sqlite_stats
from homodgcat.config import loader as cfg_l
from homodgcat.config import models as cfg_m
from homodgcat.core.logging import configure_logging
from homodgcat.core.types import CHANNELS, LOCALES
from homodgcat.pipeline import builder, checks
from homodgcat.schemas import resolver as sch_res
from homodgcat.sources import checker as src_c
from homodgcat.sources import timeline as src_tl
from homodgcat.web import runner as web_r
from homodgcat.web import settings as web_s
from homodgcat.web.runner import run_dev_server, run_web_build, run_web_server

type _Ctx = click.Context
type _PinStatus = Literal["matched", "mismatch", "unpinned", "invalid"]
type _Report = bm.BundleInspectReport | bm.ArchiveInspectReport
type _ClRow = tuple[str, str, int, int, str]

_JSON_ENC = msgspec.json.Encoder(order="deterministic")
_CHECK_SECTIONS: tuple[str, ...] = ("sources", "schemas", "substitutions")
_EL_KEYS = ("textmap", "readable", "subtitle", "dialogue")
_APP_ERRS = (EOFError, HTTPException, LitestarViteError, OSError, ValueError, KeyError)
_DLG_V = tuple(
    ("subtitles" if f.name == "quest_subtitles" else f.name, f.name)
    for f in msgspec.structs.fields(bm.DialogueCounts)
    if f.name not in {"collections_by_kind", "redacted_collections", "redacted_lines"}
)
_DLG_S = tuple(
    (k, "changelog_collections" if k == "changelog" else k)
    for k in ("collections", "quests", "lines", "speakers", "changelog")
)


def _fmt_bytes(size: int) -> str:
    val = float(size)
    for unit in ("B", "KiB", "MiB"):
        if val < 1024.0:
            return f"{size:,} B" if unit == "B" else f"{val:.2f} {unit}"
        val /= 1024.0
    return f"{val:.2f} GiB"


def _fmt_counts(counts: Mapping[str, int]) -> str:
    return ", ".join(f"{k}={v:,}" for k, v in counts.items())


def _kv(key: str, val: str, width: int = 19) -> str:
    return f"{f'  {key}:'.ljust(width)}{val}"


def _fmt_kv(header: str, rows: Iterable[tuple[str, str]], width: int = 19) -> str:
    return "\n".join((header, *(_kv(k, v, width) for k, v in rows)))


def _anchors(s: bm.Manifest | src_c.SourceCheckReport) -> str:
    ks = ["latest_rel", "previous_rel"]
    if s.latest_beta is not None or (isinstance(s, bm.Manifest) and s.previous_beta_base):
        ks += ["latest_beta", "previous_beta_base"]
    return ", ".join(f"{k}={getattr(s, k) or '-'}" for k in ks)


def _fmt_changelogs(c: bm.BundleCounts, v: bool) -> list[str]:
    t_rows, x_rows = list[_ClRow](), list[_ClRow]()
    for ch, loc in ((c2, l2) for c2 in CHANNELS for l2 in LOCALES):
        if c.changelog and (bs := c.changelog.get(ch, {}).get(loc)):
            a = sum(bk["added"].keys for bk in bs.values() if "added" in bk)
            m = sum(bk["modified"].keys for bk in bs.values() if "modified" in bk)
            ps = (
                f"{s}({', '.join(f'{k}={p.groups:,}g/{p.keys:,}k' for k, p in sorted(bk.items()))})"
                for s, bk in sorted(bs.items())
            )
            t_rows.append((ch, loc, a, m, f"    {ch}.{loc}: {'; '.join(ps)}" if v else ""))
        if c.excel_changelogs and (b := c.excel_changelogs.get(ch, {}).get(loc)):
            x_rows.append((ch, loc, b.get("added", 0), b.get("modified", 0), ""))
    out: list[str] = []
    for kind, rows in (("text", t_rows), ("excel", x_rows)):
        ch_p = [
            f"{ch}: {', '.join(f'{lo}(+{a:,}/~{m:,})' for c2, lo, a, m, _ in rows if c2 == ch)}"
            for ch in CHANNELS
            if any(c2 == ch for c2, *_ in rows)
        ]
        if ch_p:
            out.extend((_kv(f"changelog.{kind}", " | ".join(ch_p)), *(e for *_, e in rows if e)))
    return out


def _fmt_unpacked(header: str, d: Mapping[str, object]) -> str:
    sz, nf = d["total_size_bytes"], d["files_verified"]
    assert isinstance(sz, int) and isinstance(nf, int)
    pin_s = "" if d["pin_enforced"] else " (unpinned)"
    rows = [
        ("manifest_sha256", f"{d['manifest_sha256']}{pin_s}"),
        ("versions", f"latest_rel={d['latest_rel'] or '-'}, latest_beta={d['latest_beta'] or '-'}"),
        ("size", f"{_fmt_bytes(sz)} ({nf} files verified)"),
    ]
    if (ap := d.get("archive_path")) and isinstance(az := d.get("archive_size_bytes"), int):
        rows.append(("archive", f"{ap} ({_fmt_bytes(az)})"))
    return _fmt_kv(f"{header} {d['target_dir']}", rows)


@dataclass(slots=True)
class _CliOptions:
    as_json: bool = False
    quiet: bool = False
    verbose: bool = False
    silent: bool = False
    ok: bool = True


def _echo_json(payload: object) -> None:
    click.echo(msgspec.json.format(_JSON_ENC.encode(payload), indent=2).decode("utf-8"))


def _fail_json(exc: Exception, msg: str, code: int) -> NoReturn:
    _echo_json({"ok": False, "error": msg, "error_type": type(exc).__name__})
    raise click.exceptions.Exit(code) from exc


def _emit(opts: _CliOptions, payload: Mapping[str, object], text: str, *, ok: bool = True) -> None:
    if opts.as_json:
        _echo_json({"ok": ok, **payload})
    elif text:
        click.echo(text)
    if not ok:
        raise click.exceptions.Exit(1)


class _JsonGroup(click.Group):
    @override
    def make_context(
        self, info_name: str | None, args: list[str], parent: _Ctx | None = None, **extra: object
    ) -> _Ctx:
        want = "--json" in (args[: args.index("--")] if "--" in args else args)
        try:
            ctx = super().make_context(info_name, args, parent=parent, **extra)
        except click.ClickException as exc:
            if want:
                _fail_json(exc, exc.format_message(), exc.exit_code)
            raise
        ctx.meta["json_errors"] = want
        return ctx

    @override
    def invoke(self, ctx: _Ctx) -> object:
        try:
            return super().invoke(ctx)
        except click.ClickException as exc:
            if ctx.meta.get("json_errors"):
                _fail_json(exc, exc.format_message(), exc.exit_code)
            raise


class _Sha256Option(click.Option):
    @override
    def resolve_envvar_value(self, ctx: _Ctx) -> str | None:
        _ = ctx
        return os.environ.get(self.envvar) if isinstance(self.envvar, str) else None

    @override
    def type_cast_value(self, ctx: _Ctx, value: object) -> str | None:
        if value is None:
            return None
        try:
            return manifest.normalize_sha256(str(value))
        except ValueError as exc:
            raise click.BadParameter(str(exc), ctx=ctx, param=self) from exc


@contextmanager
def _run_ctx(ctx: _Ctx) -> Generator[tuple[_CliOptions, Callable[[int, int, str], None]]]:
    opts = ctx.ensure_object(_CliOptions)
    if opts.quiet and opts.verbose:
        raise click.UsageError("Options --quiet and --verbose are mutually exclusive.", ctx=ctx)
    opts.ok, opts.silent = True, opts.quiet or (opts.as_json and not opts.verbose)
    lvl = logging.DEBUG if opts.verbose else (logging.ERROR if opts.silent else logging.WARNING)
    ctx.call_on_close(configure_logging(lvl))
    start, last, steps = time.monotonic(), None, 0

    def _note(msg: str) -> float:
        now = time.monotonic()
        if not opts.silent:
            if opts.verbose and last is not None:
                click.echo(f"  completed in {now - last:.2f}s", err=True)
            click.echo(msg, err=True)
        return now

    def _stage(step: int, total: int, label: str) -> None:
        nonlocal last, steps
        last, steps = _note(f"[{step or steps + 1}/{total}] {label}..."), steps + 1

    try:
        yield opts, _stage
    except (*_APP_ERRS, RuntimeError, sqlite3.Error, tarfile.TarError, zstd.ZstdError) as exc:
        if steps:
            _note(f"Failed in {time.monotonic() - start:.2f}s")
        if opts.as_json:
            _fail_json(exc, str(exc), 1)
        raise click.ClickException(str(exc)) from exc
    else:
        if steps:
            _note(f"{'Done' if opts.ok else 'Failed'} in {time.monotonic() - start:.2f}s")


def _pin_path(*, write: bool = False) -> Path:
    cwd, res, rel = Path.cwd(), Path.cwd().resolve(), cfg_m.DEFAULT_MANIFEST_PIN_PATH
    dirs = (res, *res.parents)
    ws = next((p for p in dirs if (p / "config").is_dir() and (p / "web").is_dir()), None)
    if write:
        return (res if (res / "config").is_dir() else ws or res) / rel
    hits = (c for b in (cwd, ws) if b and os.path.lexists(c := b / rel))
    return next(hits, web_s.default_project_root() / rel)


def _eval_pin(actual_sha256: str) -> tuple[_PinStatus, str | None]:
    if not os.path.lexists(pin_path := _pin_path()):
        return "unpinned", None
    try:
        pinned = cfg_l.load_manifest_pin(pin_path)
    except cfg_m.ConfigError:
        return "invalid", None
    return ("matched" if actual_sha256 == pinned else "mismatch"), pinned


def _resolve_pin(
    ctx: _Ctx, sha: str | None, *, no_pin: bool | None = None, req: bool = False, env: bool = False
) -> str | None:
    ps, src = ParameterSource, ctx.get_parameter_source("sha")
    cli_sha = sha is not None and src == ps.COMMANDLINE
    req_cli = ctx.get_parameter_source("pin") == ps.COMMANDLINE
    if cli_sha and (no_pin or (no_pin is None and req and req_cli)):
        opt = "--no-pin" if no_pin else "--pin"
        msg = f"Options {opt} and --manifest-sha256 are mutually exclusive."
        raise click.UsageError(msg, ctx=ctx)
    if no_pin:
        return None
    eff = None if (no_pin is None and req and not env and src == ps.ENVIRONMENT) else sha
    need, pin_path, root = no_pin is not None or req, _pin_path(), web_s.default_project_root()
    try:
        return web_s.resolve_manifest_pin(
            root, explicit_sha256=eff, require_pin=need, pin_path=pin_path
        )
    except cfg_m.ConfigError as exc:
        if os.path.lexists(pin_path):
            raise
        opt_s = "a specific bundle, or --no-pin to skip pin verification"
        t = opt_s if no_pin is not None else "against an explicit pin"
        raise cfg_m.ConfigError(f"{exc} (pass --manifest-sha256 <SHA256> to verify {t})") from exc


def _ensure_sources(sources: Path, label: str, *, validate_subs: bool = True) -> None:
    cfg_l.load_registry()
    if validate_subs:
        cfg_l.load_substitutions()
    if not (resolved := sources.expanduser()).is_file():
        raise cfg_m.ConfigError(
            f"Local sources config not found: {resolved}. "
            f"'homodgcat {label}' requires upstream repos configured in sources.json. "
            "Copy sources.example.json to sources.json to build locally, "
            "or run 'homodgcat fetch' to download the official pre-built bundle."
        )


def _inspect_target(path: Path, ver: bool, exp: str | None = None, cnt: bool = True) -> _Report:
    if not path.exists():
        raise FileNotFoundError(f"Bundle or archive not found: {path}")
    if path.is_file():
        return archive.inspect_archive(path, verify_checksums=ver, expected_manifest_sha256=exp)
    return manifest.inspect_bundle(
        path, verify_checksums=ver, include_counts=cnt, expected_manifest_sha256=exp
    )


def _emit_inspect(
    opts: _CliOptions, r: _Report, pin: tuple[_PinStatus, str | None], hdr: str | None = None
) -> None:
    ok, v, mf, fb = r.checksums_ok is not False, opts.verbose, r.manifest, _fmt_bytes
    if opts.as_json:
        data = msgspec.structs.asdict(r)
        if not v:
            data.pop("versions", None)
            mf_d = msgspec.structs.asdict(mf)
            mf_d.pop("sha256", None)
            data["manifest"] = {**mf_d, "file_count": len(mf.sha256)}
        if hdr is not None:
            for k in ("checksums_ok", "checksum_errors"):
                data.pop(k, None)
        data["pin_status"], data["pinned_sha256"] = pin
        _emit(opts, data, "", ok=ok)
        return
    tgt = r.bundle_dir if isinstance(r, bm.BundleInspectReport) else r.archive_path
    kind = "Bundle" if isinstance(r, bm.BundleInspectReport) else "Archive"
    lines = [
        f"{hdr or kind}: {tgt}",
        _kv("manifest_sha256", f"{r.manifest_sha256} (pin: {pin[0]})"),
        _kv("built_at_utc", mf.built_at_utc),
        _kv("anchors", _anchors(mf)),
    ]
    if isinstance(r, bm.BundleInspectReport):
        if nv := len(r.versions):
            rn = sum(ver.channel == "REL" for ver in r.versions)
            lines.append(_kv("versions", f"{nv} ({rn} REL, {nv - rn} BETA)"))
        elif r.counts is not None:
            lines.append(_kv("versions", str(r.counts.versions)))
    for tag, ch in (("rel: ", mf.effective_latest.rel), ("beta:", mf.effective_latest.beta)):
        if ch is not None:
            el = " ".join(f"{k}={getattr(ch, k) or '-'}" for k in _EL_KEYS)
            lines.append(f"  effective_latest.{tag} {el}")
    if sf := r.schema_files:
        u = "" if len(sf) == 1 else "s"
        lines.append(_kv("schemas", f"{len(sf)} file{u} ({', '.join(sf)})"))
    if isinstance(r, bm.BundleInspectReport):
        if (c := r.counts) is not None:
            loc = _fmt_counts(c.distinct_texts_by_locale)
            t_s = f"distinct={c.distinct_texts:,}" + (f" ({loc})" if loc else "")
            r_s = f"records={c.text_records:,}, readable_titles={c.readable_titles:,}"
            lines.append(_kv("texts", f"{t_s}, {r_s}"))
            lines.append(_kv("excel", f"files={c.excel_files:,}, text_refs={c.text_excel_refs:,}"))
            lines.extend(_fmt_changelogs(c, v))
            for ch in CHANNELS:
                if not (c.dialogue and (dc := c.dialogue.get(ch))):
                    continue
                body = ", ".join(f"{k}={getattr(dc, a):,}" for k, a in (_DLG_V if v else _DLG_S))
                rc, rl = dc.redacted_collections, dc.redacted_lines
                red = f", redacted={rc:,} ({rl:,} line{'' if rl == 1 else 's'})" if rc or rl else ""
                lines.append(_kv(f"dialogue.{ch.lower()}", f"{body}{red}"))
                if v and dc.collections_by_kind:
                    lines.append(f"    by_kind:       {_fmt_counts(dc.collections_by_kind)}")
        tc, te = r.tantivy_chs_size_bytes, r.tantivy_en_size_bytes
        sz = [f"sqlite={fb(r.sqlite_size_bytes)}"]
        sz += [f"tantivy_chs={fb(tc)}", f"tantivy_en={fb(te)}"] if v else [f"tantivy={fb(tc + te)}"]
        sz += [f"schemas={fb(r.schemas_size_bytes)}"] if r.schemas_size_bytes > 0 else []
        lines.append(_kv("sizes", f"total={fb(r.total_size_bytes)} ({', '.join(sz)})"))
    else:
        lines.append(_kv("size", fb(r.archive_size_bytes)))
    if hdr is None:
        ok_s = f"OK ({len(mf.sha256)} files verified)" if r.checksums_ok else "FAILED"
        st = "skipped" if r.checksums_ok is None else ok_s
        lines.extend((_kv("checksums", st), *(f"    - {e}" for e in r.checksum_errors)))
    _emit(opts, {}, "\n".join(lines), ok=ok)


def _check_cmd(ctx: _Ctx, sources: Path, workers: int | None, only: tuple[str, ...]) -> None:
    with _run_ctx(ctx) as (opts, stage):
        toks = [c for r in only for t in r.split(",") if (c := t.strip().lower())]
        bad = next((t for t in toks if t not in _CHECK_SECTIONS), "")
        if only and (not toks or bad):
            alw = ", ".join(_CHECK_SECTIONS)
            msg = f"Invalid check section {bad!r}; expected one of: {alw}"
            if not bad:
                msg = f"Expected at least one check section ({alw})."
            raise click.BadParameter(msg, ctx=ctx, param_hint="'--only'")
        sel = set(toks) if only else set(_CHECK_SECTIONS)
        r_src, r_sch, r_sub = (s in sel for s in _CHECK_SECTIONS)
        _ensure_sources(sources, "check", validate_subs=r_sub)
        sr = sc = sub = None
        if r_src:
            stage(0, len(sel), "Checking data sources")
            sr = src_c.check_sources(sources)
        if (r_sch or r_sub) and (sr is None or sr.ok):
            with src_tl.load_timeline(sources) as tl:
                if r_sch:
                    stage(0, len(sel), "Resolving and validating active schemas")
                    sc = sch_res.check_active_schemas(
                        tl, include_diagnostics=opts.verbose, max_workers=workers
                    )
                if r_sub:
                    stage(0, len(sel), "Checking active substitutions")
                    sub = checks.check_active_substitutions(tl)
        opts.ok = all(r is None or r.ok for r in (sr, sc, sub))
    if opts.as_json:
        _emit(opts, {"sources": sr, "schemas": sc, "substitutions": sub}, "", ok=opts.ok)
        return
    v, lines = opts.verbose, list[str]()
    if sr is not None:
        v_s = f"{sr.distinct_versions} distinct ({sr.rel_versions} REL, {sr.beta_versions} BETA)"
        lines.append(f"Versions: {v_s} | {_anchors(sr)}")
        for s in sr.sources:
            tags = ", ".join((s.kind, s.channel, *(("supplementary",) if s.supplementary else ())))
            head = f"[{'OK' if s.ok else 'FAIL'}] {s.id} ({tags})"
            lines.append(f"{head} mapped={s.mapped_count} latest={s.latest_mapped_version or '-'}")
            lines.extend(f"  ERROR: {e}" for e in s.errors)
            if unm := s.unmapped_commits:
                shown = unm if v else unm[:5]
                lines.append(f"  INFO: {len(unm)} newer unmapped commit(s) on HEAD:")
                for c in shown:
                    chg = f" [changed: {', '.join(c.dirs_changed)}]" if c.dirs_changed else ""
                    lines.append(f"    {c.sha} {c.date} {c.subject}{chg}")
                if (rem := len(unm) - len(shown)) > 0:
                    lines.append(f"    ... and {rem} more (re-run with -v or --json for full list)")
        for i in sr.unconfigured:
            lines.append(f"[SKIP] {i} (not configured or disabled in {sources.name})")
    for sn in sc.snapshots if sc is not None else ():
        mt = "" if sn.mapping_version == sn.snapshot_version else f" (mapping {sn.mapping_version})"
        tr = f" ({_fmt_counts(sn.tiers)})" if v and sn.tiers else ""
        err = sn.error or "unknown schema error"
        det = f"{sn.tables} tables, {sn.fields} fields{tr}" if sn.ok else err
        lines.append(f"[{'OK' if sn.ok else 'FAIL'}] schema {sn.snapshot_version}{mt}: {det}")
    if sub is not None:
        chk, n = ", ".join(sub.checked_versions), len(sub.unmapped_realnames)
        tail = "0 unmapped REALNAME IDs" if sub.ok else f"{n} unmapped REALNAME ID(s)"
        lines.append(f"[{'OK' if sub.ok else 'FAIL'}] substitutions (active latest: {chk}): {tail}")
        for item in () if sub.ok else sub.unmapped_realnames:
            lines.append(f"  REALNAME ID {item.id}: {item.count} occurrence(s)")
            for s in item.samples:
                lines.append(f"    [{s.version} {s.locale} {s.source} {s.key}] {s.text}")
    _emit(opts, {}, "\n".join(lines), ok=opts.ok)


def _build_bundle_cmd(ctx: _Ctx, sources: Path, out: Path, workers: int | None) -> None:
    bdir, cap = out.resolve(), list[tuple[list[bm.VersionRow], bm.BundleCounts]]()
    with _run_ctx(ctx) as (opts, stage):
        _ensure_sources(sources, "build bundle")
        mf = builder.build_bundle(
            out_dir=bdir,
            sources_path=sources,
            workers=workers,
            on_stage=stage,
            on_stats=lambda v, c: cap.append((v, c)),
        )
        sha = manifest.compute_file_sha256(bdir / bm.MANIFEST_FILENAME)
        vers, cnts = cap[0] if cap else read_sqlite_stats(bdir / bm.SQLITE_FILENAME)
        rep = manifest.build_bundle_inspect_report(
            bdir,
            manifest=mf,
            manifest_sha256=sha,
            versions=vers,
            counts=cnts,
            checksums_ok=True,
            checksum_errors=[],
        )
        pin = _eval_pin(sha)
    _emit_inspect(opts, rep, pin, "Built bundle")


def _build_web_cmd(ctx: _Ctx, asset_url: str | None) -> None:
    with _run_ctx(ctx) as (opts, stage):
        stage(1, 1, "Building web assets")
        wo = web_r.WebBuildOptions(
            asset_url=asset_url, quiet=opts.quiet, verbose=opts.verbose, capture_output=opts.as_json
        )
        r = run_web_build(wo)
    rows = (
        ("manifest", f"{r.manifest_path} ({r.entry_count} entries)"),
        ("files", f"{r.asset_count} ({_fmt_bytes(r.total_size_bytes)})"),
        ("types", "updated" if r.types_updated else "unchanged"),
    )
    _emit(opts, msgspec.structs.asdict(r), _fmt_kv(f"Built web assets at {r.assets_dir}", rows, 12))


def _pack_cmd(
    ctx: _Ctx, bundle: Path, arc: Path | None, workers: int | None, level: int, verify: bool
) -> None:
    bdir = bundle.resolve()
    tgt = bdir.parent / f"{bdir.name}.tar.zst" if arc is None else arc.resolve()
    with _run_ctx(ctx) as (opts, stage):
        stage(1, 1, "Packing .tar.zst archive")
        p = archive.pack_bundle(bdir, tgt, level=level, nb_workers=workers, verify_checksums=verify)
        mf, sha = manifest.read_manifest_with_sha256(bdir)
        sz, (st, psha) = p.stat().st_size, _eval_pin(sha)
    rows = (
        ("bundle", str(bdir)),
        ("manifest_sha256", f"{sha} (pin: {st})"),
        ("size", f"{_fmt_bytes(sz)} ({len(mf.sha256)} files)"),
    )
    data = {
        "bundle_dir": str(bdir),
        "archive_path": str(p),
        "archive_size_bytes": sz,
        "manifest_sha256": sha,
        "pin_status": st,
        "pinned_sha256": psha,
        "file_count": len(mf.sha256),
        "schema_files": manifest.manifest_schema_files(mf),
    }
    _emit(opts, data, _fmt_kv(f"Packed archive at {p}", rows))


def _unpack_cmd(ctx: _Ctx, arc: Path, dest: Path, ovw: bool, np: bool, sha: str | None) -> None:
    with _run_ctx(ctx) as (opts, stage):
        pin = _resolve_pin(ctx, sha, no_pin=np)
        stage(1, 1, "Unpacking and verifying archive")
        ext = archive.unpack_bundle(arc, dest, overwrite=ovw, expected_manifest_sha256=pin)
        r = manifest.inspect_bundle(
            ext, verify_checksums=False, include_counts=False, expected_manifest_sha256=pin
        )
    mf = r.manifest
    data: dict[str, object] = {
        "archive_path": str(arc.resolve()),
        "target_dir": str(ext),
        "manifest_sha256": r.manifest_sha256,
        "pin_enforced": pin is not None,
        "latest_rel": mf.latest_rel,
        "latest_beta": mf.latest_beta,
        "schema_files": r.schema_files,
        "files_verified": len(mf.sha256),
        "total_size_bytes": r.total_size_bytes,
    }
    _emit(opts, data, _fmt_unpacked("Unpacked bundle to", data))


def _fetch_cmd(ctx: _Ctx, dest: Path, url: str, np: bool, sha: str | None, **kw: object) -> None:
    last, fb, keep = -1, _fmt_bytes, kw["keep"]
    assert keep is None or isinstance(keep, Path)

    def _on_prog(got: int, total: int | None) -> None:
        nonlocal last
        if opts.silent or got <= 0:
            return
        if total and total > 0:
            pct = min(100, (got * 100) // total)
            if (bkt := 11 if got >= total else pct // 10) > last:
                last = bkt
                click.echo(f"  downloaded {fb(got)} / {fb(total)} ({pct}%)", err=True)
        elif last < 0 or got - last >= 16 << 20:
            last = got
            click.echo(f"  downloaded {fb(got)}", err=True)

    with _run_ctx(ctx) as (opts, stage):
        pin = _resolve_pin(ctx, sha, no_pin=np)
        res = fetch.fetch_bundle(
            dest,
            url=url,
            expected_manifest_sha256=pin,
            overwrite=bool(kw["ovw"]),
            force=bool(kw["force"]),
            keep_archive_path=keep,
            on_download_start=lambda: stage(1, 1, f"Fetching bundle from {url}"),
            on_progress=_on_prog,
        )
    data: dict[str, object] = {"pin_enforced": pin is not None, **msgspec.structs.asdict(res)}
    hdr = "Fetched bundle to" if res.downloaded else "Bundle already up to date at"
    _emit(opts, data, _fmt_unpacked(hdr, data))


def _inspect_cmd(ctx: _Ctx, bundle: Path, no_verify: bool, pin: bool, sha: str | None) -> None:
    with _run_ctx(ctx) as (opts, _):
        exp = _resolve_pin(ctx, sha, req=pin)
        rep = _inspect_target(bundle, not no_verify, exp)
        pin_info = _eval_pin(rep.manifest_sha256)
    _emit_inspect(opts, rep, pin_info)


def _pin_cmd(ctx: _Ctx, bundle: Path, out: Path | None, verify: bool) -> None:
    tgt, pout = bundle.resolve(), (_pin_path(write=True) if out is None else out).resolve()
    with _run_ctx(ctx) as (opts, _):
        rep = _inspect_target(tgt, verify, cnt=False)
        if rep.checksums_ok is False:
            errs = "; ".join(rep.checksum_errors[:5])
            raise ValueError(f"Bundle checksum verification failed: {errs}")
        sha, prev = rep.manifest_sha256, None
        with suppress(cfg_m.ConfigError):
            prev = cfg_l.load_manifest_pin(pout) if pout.is_file() else None
        cfg_l.write_manifest_pin(sha, pout)
    ch = prev != sha
    data = {
        "source": str(tgt),
        "pin_path": str(pout),
        "manifest_sha256": sha,
        "previous_sha256": prev,
        "changed": ch,
    }
    hdr = f"Pinned {pout} ({'updated' if ch else 'unchanged'})"
    _emit(opts, data, _fmt_kv(hdr, (("source", str(tgt)), ("manifest_sha256", sha))))


def _run_server(ctx: _Ctx, bundle: Path, sha: str | None, **kw: object) -> None:
    bdir, cli_src = bundle.resolve(), ParameterSource.COMMANDLINE
    with _run_ctx(ctx) as (opts, _):
        vu_s = str(kw["voice_url"]).strip() if kw["voice_url"] is not None else ""
        vd_s = str(kw["voice_dir"]).strip() if kw["voice_dir"] is not None else ""
        for nm, s in (("voice_url", vu_s), ("voice_dir", vd_s)):
            if kw[nm] is not None and not s and ctx.get_parameter_source(nm) == cli_src:
                fl = f"--{nm.replace('_', '-')}"
                msg = f"Option {fl} must not be empty."
                raise click.BadParameter(msg, ctx=ctx, param_hint=f"'{fl}'")
        try:
            vu = web_s.normalize_voice_url(vu_s) if vu_s else None
        except ValueError as exc:
            raise click.BadParameter(str(exc), ctx=ctx, param_hint="'--voice-url'") from exc
        vd_r = kw["voice_dir"]
        vd = vd_r.expanduser().resolve() if isinstance(vd_r, Path) and vd_s else None
        if vu and vd:
            msg = "Options --voice-url and --voice-dir are mutually exclusive."
            raise click.UsageError(msg, ctx=ctx)
        if vd is not None and not vd.exists():
            raise FileNotFoundError(f"Voice directory not found: {vd}")
        if vd is not None and not vd.is_dir():
            raise NotADirectoryError(f"Voice path is not a directory: {vd}")
        is_srv, req_pin = "workers" in kw, bool(kw.pop("pin", False))
        exp = _resolve_pin(ctx, sha, req=req_pin, env=True) if is_srv else sha
        manifest.read_manifest_with_sha256(bdir, expected_manifest_sha256=exp)
        kw |= {
            "bundle_dir": bdir,
            "manifest_sha256": exp,
            "voice_url": vu,
            "voice_dir": vd,
            "log_level": "DEBUG" if opts.verbose else ("ERROR" if opts.quiet else None),
            "log_json": True if opts.as_json else None,
        }
        if is_srv:
            run_web_server(msgspec.convert({**kw, "require_pin": req_pin}, web_r.ServeOptions))
        else:
            run_dev_server(msgspec.convert(kw, web_r.DevOptions))


def _opt(
    decls: str, desc: str, ptype: object = None, default: object = UNSET, env: str | None = None
) -> click.Option:
    return click.Option(
        decls.split(),
        type=None if ptype is bool else ptype,
        is_flag=True if ptype is bool else None,
        default=default,
        show_default=default not in (UNSET, None),
        envvar=env,
        show_envvar=env is not None,
        help=desc,
    )


def _arg(
    name: str, mv: str, ptype: object, default: object = UNSET, env: str | None = None
) -> click.Argument:
    return click.Argument(
        [name], metavar=mv, type=ptype, default=default, envvar=env, required=default is UNSET
    )


def _common(jh: str) -> tuple[click.Parameter, ...]:
    def _cb(ctx: _Ctx, p: click.Parameter, v: bool) -> None:
        if v and p.name:
            setattr(ctx.ensure_object(_CliOptions), p.name, True)

    return tuple(
        click.Option(d.split(), is_flag=True, expose_value=False, callback=_cb, help=h)
        for d, h in (
            ("--json as_json", jh),
            ("-q --quiet", "Suppress progress and warnings."),
            ("-v --verbose", "Verbose timing and diagnostics."),
        )
    )


_VER = "0.0.0"
with suppress(metadata.PackageNotFoundError):
    _VER = metadata.version("homodgcat")
_COMMON = _common("Output structured JSON on stdout (quiet stderr unless -v).")
_SRV_COMMON = _common("Output structured JSON for startup errors and server logs.")
_DESC = "homodgcat — Genshin Impact localized text pipeline, bundle & web CLI."
main = _JsonGroup("main", params=list(_COMMON), help=_DESC)
click.version_option(_VER, prog_name="homodgcat", message="%(prog)s %(version)s")(main)
_BLD = click.Group("build", params=list(_COMMON), help="Build data bundles or web frontend assets.")
main.add_command(_BLD)

_FILE_T = click.Path(dir_okay=False, path_type=Path)
_DIR_T = click.Path(file_okay=False, path_type=Path)
_PATH_T = click.Path(path_type=Path)
_PORT_T, _POS_INT, _DEF_B = click.IntRange(1, 65535), click.IntRange(min=1), Path("dist/bundle")
_BDIR = _arg("bundle", "[BUNDLE]", _DIR_T, _DEF_B, "HOMODGCAT_BUNDLE")
_BPATH = _arg("bundle", "[BUNDLE]", _PATH_T, _DEF_B, "HOMODGCAT_BUNDLE")
_DEST = _arg("dest", "[DEST]", _DIR_T, _DEF_B)
_ARC_O, _ARC_R = _arg("arc", "[ARCHIVE]", _FILE_T, None), _arg("arc", "ARCHIVE", _FILE_T)
_SRC = _opt("--sources", "Sources JSON.", _FILE_T, cfg_m.DEFAULT_SOURCES_PATH, "HOMODGCAT_SOURCES")
_WRK = _opt("-w --workers", "Worker limit (auto).", _POS_INT, None, "HOMODGCAT_WORKERS")
_ONLY = click.Option(["--only"], multiple=True, metavar="SECTION", help="Check sections.")
_OUT_D = _opt("-o --out", "Target bundle directory.", _DIR_T, _DEF_B)
_ASSET = _opt("--asset-url", "Override static asset URL prefix.")
_LVL = _opt("--level", "Zstandard compression level.", click.IntRange(1, 22), 9)
_VER_O = _opt("--verify", "Verify bundle file SHA-256 checksums.", bool)
_OVW = _opt("--overwrite ovw", "Replace DEST if it already exists.", bool)
_URL = _opt("--url", "Bundle URL.", None, bm.DEFAULT_BUNDLE_URL, "HOMODGCAT_BUNDLE_URL")
_FRC = _opt("--force", "Re-download even if DEST matches pin.", bool)
_KEEP = _opt("--keep-archive keep", "Save verified .tar.zst to path.", _FILE_T)
_NOVER = _opt("--no-verify", "Skip data-file SHA-256 verification.", bool)
_PIN_O = _opt("--pin", "Require config/manifest.sha256 match.", bool)
_PIN_OUT = _opt("-o --out", "Pin file path to write.", _FILE_T)
_SHA = _Sha256Option(
    ["--manifest-sha256", "sha"],
    envvar="HOMODGCAT_MANIFEST_SHA256",
    show_envvar=True,
    metavar="SHA256",
    help=f"Expected SHA-256 of {bm.MANIFEST_FILENAME}.",
)
_NOPIN = (_opt("--no-pin np", "Skip config/manifest.sha256 pin verification.", bool), _SHA)
_HOST = _opt("--host", "Bind address.", default="127.0.0.1", env="HOMODGCAT_HOST")
_PORT = _opt("-p --port", "Bind port.", _PORT_T, 8000, "HOMODGCAT_PORT")
_SRV_H = (_BDIR, _HOST, _PORT)
_VCHK = _opt("--verify-checksums", "Verify checksums.", bool, env="HOMODGCAT_VERIFY_CHECKSUMS")
_VURL = _opt("--voice-url", "Remote voice audio base URL.", env="HOMODGCAT_VOICE_URL")
_VDIR = _opt("--voice-dir", "Local voice audio dir.", _DIR_T, env="HOMODGCAT_VOICE_DIR")
_SRV_T = (_VCHK, _SHA, _VURL, _VDIR)
_WEB_W = _opt("-w --workers", "Granian workers.", _POS_INT, 1, "HOMODGCAT_WEB_WORKERS")
_SRV_P = _opt("--pin", "Require pin match.", bool, env="HOMODGCAT_REQUIRE_PIN")
_VITE_P = _opt("--vite-port", "Vite HMR port.", _PORT_T, env="VITE_PORT")
_REL_O = _opt("--reload/--no-reload reload", "Auto-reload Python backend.", default=True)


def _add(name: str, cb: Callable[..., object], desc: str, ps: tuple[click.Parameter, ...]) -> None:
    if _BDIR in ps or _BPATH in ps:
        desc = f"{desc} BUNDLE defaults to dist/bundle or HOMODGCAT_BUNDLE."
    c = _SRV_COMMON if cb is _run_server else _COMMON
    cmd = click.Command(name, callback=click.pass_context(cb), params=[*ps, *c], help=desc)
    (_BLD if name in {"bundle", "web"} else main).add_command(cmd)


_add("check", _check_cmd, "Validate sources, schemas, and substitutions.", (_SRC, _WRK, _ONLY))
_add("bundle", _build_bundle_cmd, "Compile data bundle.", (_SRC, _OUT_D, _WRK))
_add("web", _build_web_cmd, "Sync TS types and build frontend assets.", (_ASSET,))
_add("pack", _pack_cmd, "Pack bundle into .tar.zst.", (_BDIR, _ARC_O, _WRK, _LVL, _VER_O))
_add("unpack", _unpack_cmd, "Unpack and verify .tar.zst archive.", (_ARC_R, _DEST, _OVW, *_NOPIN))
_add("fetch", _fetch_cmd, "Fetch official bundle.", (_DEST, _URL, _OVW, _FRC, _KEEP, *_NOPIN))
_add("inspect", _inspect_cmd, "Inspect bundle or archive.", (_BPATH, _NOVER, _PIN_O, _SHA))
_add("pin", _pin_cmd, "Write config/manifest.sha256 from bundle.", (_BPATH, _PIN_OUT, _VER_O))
_add("serve", _run_server, "Start production web server.", (*_SRV_H, _WEB_W, _SRV_P, *_SRV_T))
_add("dev", _run_server, "Start local dev server.", (*_SRV_H, _VITE_P, _REL_O, *_SRV_T))
