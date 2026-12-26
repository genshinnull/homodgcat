from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import msgspec

from homodgcat.bundle import models as bm
from homodgcat.bundle.connection import open_readonly_sqlite
from homodgcat.core.codec import atomic_write_bytes, normalize_sha256_hex
from homodgcat.core.resources import resolve_build_concurrency
from homodgcat.core.types import CHANNELS

_MANIFEST_ENCODER = msgspec.json.Encoder(order="deterministic")
_MANIFEST_DECODER = msgspec.json.Decoder(bm.Manifest)
_VER_COLS = ("code", "label", "channel", "seq_idx", "has_textmap", "has_readable", "has_subtitle")
_DLG_BASE = ("chapters", "quests", "subquests", "quest_subtitles", "activities")
_DLG_CL = ("changelog_collections", "changelog_speakers")
_DLG_SHARED = ("conversations", "lines", "speakers")
_DLG_ALL = (*_DLG_BASE, *_DLG_CL, "redacted_collections", "redacted_lines", *_DLG_SHARED)
_DLG_NONEMPTY = (*_DLG_BASE[:2], *_DLG_BASE[3:], *_DLG_SHARED)
_DLG_TABLES = (*_DLG_BASE, *(f"dialogue_{c}" for c in _DLG_CL))
_BASE_COUNT_SQL = "SELECT " + ", ".join(
    f"(SELECT COUNT(*) FROM {t})" for t in ("readable_titles", "excel_files", "text_excel_refs")
)
_DLG_COUNT_SQL = (
    "SELECT "
    + ", ".join(f"(SELECT COUNT(*) FROM {t} WHERE channel=:ch)" for t in _DLG_TABLES)
    + ", (SELECT COUNT(*) FROM dialogue_collections WHERE channel=:ch AND redacted_line_count>0)"
    + ", (SELECT COALESCE(SUM(redacted_line_count),0) FROM dialogue_collections WHERE channel=:ch)"
)
_SHARED_DLG_SQL = " UNION ALL ".join(
    f"SELECT COALESCE(SUM(in_rel),0), COALESCE(SUM(in_beta),0) FROM {t}"
    for t in ("conversations", "dialogue_lines", "speakers")
)
normalize_sha256 = normalize_sha256_hex


def is_ignored_bundle_file(path: Path) -> bool:
    n = path.name
    lock = n.startswith(".tantivy-") and n.endswith(".lock")
    return n == ".DS_Store" or n.startswith("._") or lock


def compute_file_sha256(path: str | Path) -> str:
    with Path(path).open("rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def _hash_files(paths: Sequence[Path], *, max_workers: int | None = None) -> list[str]:
    if max_workers is not None and max_workers < 1:
        raise ValueError("max_workers must be >= 1")
    cap = resolve_build_concurrency().manifest_workers if max_workers is None else max_workers
    if len(paths) <= 1 or cap <= 1:
        return [compute_file_sha256(p) for p in paths]
    with ThreadPoolExecutor(max_workers=min(len(paths), cap, 8)) as pool:
        return list(pool.map(compute_file_sha256, paths))


def iter_bundle_data_files(bundle_dir: str | Path) -> list[tuple[str, Path]]:
    root = Path(bundle_dir)
    files = [sf] if (sf := root / bm.SQLITE_FILENAME).is_file() else []
    for sub in (bm.TANTIVY_DIRNAME, bm.SCHEMAS_DIRNAME):
        if (d := root / sub).is_dir():
            files.extend(c for c in d.rglob("*") if c.is_file() and not is_ignored_bundle_file(c))
    return sorted(((fp.relative_to(root).as_posix(), fp) for fp in files), key=lambda x: x[0])


def manifest_schema_files(manifest: bm.Manifest) -> list[str]:
    pfx = f"{bm.SCHEMAS_DIRNAME}/"
    return sorted(k.removeprefix(pfx) for k in manifest.sha256 if k.startswith(pfx))


def collect_bundle_checksums(
    bundle_dir: str | Path,
    *,
    precomputed_sha256: Mapping[str, str] | None = None,
    max_workers: int | None = None,
) -> dict[str, str]:
    entries, done = iter_bundle_data_files(bundle_dir), dict(precomputed_sha256 or {})
    todo = [(rel, fp) for rel, fp in entries if rel not in done]
    hashes = _hash_files([fp for _, fp in todo], max_workers=max_workers)
    done.update(zip((r for r, _ in todo), hashes, strict=True))
    return {rel: done[rel] for rel, _ in entries}


def build_manifest(
    *,
    bundle_dir: str | Path,
    latest_rel: str | None,
    previous_rel: str | None,
    latest_beta: str | None,
    previous_beta_base: str | None,
    effective_latest: bm.EffectiveLatest,
    built_at_utc: str | None = None,
    precomputed_sha256: Mapping[str, str] | None = None,
    max_workers: int | None = None,
) -> bm.Manifest:
    return bm.Manifest(
        built_at_utc=built_at_utc or datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        latest_rel=latest_rel,
        previous_rel=previous_rel,
        latest_beta=latest_beta,
        previous_beta_base=previous_beta_base,
        effective_latest=effective_latest,
        sha256=collect_bundle_checksums(
            bundle_dir, precomputed_sha256=precomputed_sha256, max_workers=max_workers
        ),
    )


def write_manifest(bundle_dir: str | Path, manifest: bm.Manifest) -> Path:
    data = msgspec.json.format(_MANIFEST_ENCODER.encode(manifest), indent=2) + b"\n"
    return atomic_write_bytes(Path(bundle_dir) / bm.MANIFEST_FILENAME, data)


def normalize_optional_sha256(digest: str | None) -> str | None:
    return None if digest is None else normalize_sha256_hex(digest)


def decode_manifest_with_sha256(
    raw: bytes, *, expected_manifest_sha256: str | None = None
) -> tuple[bm.Manifest, str]:
    exp = normalize_optional_sha256(expected_manifest_sha256)
    act = hashlib.sha256(raw).hexdigest()
    if exp is not None and act != exp:
        raise ValueError(f"Bundle manifest sha256 mismatch: expected {exp}, got {act}")
    return _MANIFEST_DECODER.decode(raw), act


def read_manifest_with_sha256(
    bundle_dir: str | Path, *, expected_manifest_sha256: str | None = None
) -> tuple[bm.Manifest, str]:
    exp = normalize_optional_sha256(expected_manifest_sha256)
    if not (path := Path(bundle_dir) / bm.MANIFEST_FILENAME).is_file():
        raise FileNotFoundError(f"Bundle manifest not found: {path}")
    return decode_manifest_with_sha256(path.read_bytes(), expected_manifest_sha256=exp)


def verify_bundle_checksums(bundle_dir: str | Path, manifest: bm.Manifest) -> list[str]:
    root = Path(bundle_dir).resolve()
    errors: list[str] = []
    if bm.SQLITE_FILENAME not in manifest.sha256:
        errors.append(f"missing required manifest entry: {bm.SQLITE_FILENAME}")
    symlinks: set[str] = set()
    pending: list[tuple[str, str, Path]] = []
    for rel, exp in sorted(manifest.sha256.items()):
        rp, raw_p = Path(rel), root / rel
        if (
            rp.is_absolute()
            or ".." in rp.parts
            or (not raw_p.is_symlink() and not raw_p.resolve().is_relative_to(root))
        ):
            errors.append(f"path escapes bundle directory: {rel}")
        elif raw_p.is_symlink() or ((real_p := raw_p.resolve()).is_file() and real_p != raw_p):
            errors.append(f"symlink not allowed in bundle: {rel}")
            symlinks.add(rel)
        elif not real_p.is_file():
            errors.append(f"missing file: {rel}")
        else:
            pending.append((rel, exp, real_p))
    for (r, e, _), a in zip(pending, _hash_files([fp for _, _, fp in pending]), strict=True):
        if a != e:
            errors.append(f"sha256 mismatch for {r}: expected {e}, got {a}")
    known = set(manifest.sha256) | {bm.MANIFEST_FILENAME}
    for c in sorted(root.rglob("*")) if root.is_dir() else ():
        rel = c.relative_to(root).as_posix()
        if c.is_symlink():
            if rel not in symlinks:
                errors.append(f"symlink not allowed in bundle: {rel}")
        elif c.is_file() and not is_ignored_bundle_file(c) and rel not in known:
            errors.append(f"unexpected file: {rel}")
    return errors


def _dir_size(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    if not path.is_dir():
        return 0
    return sum(
        c.stat().st_size for c in path.rglob("*") if c.is_file() and not is_ignored_bundle_file(c)
    )


def read_sqlite_stats(sqlite_path: str | Path) -> tuple[list[bm.VersionRow], bm.BundleCounts]:
    loc_m, src_m, conv = bm.CODE_TO_LOCALE, bm.CODE_TO_TEXT_SOURCE, msgspec.convert
    pair = bm.ChangelogCountPair
    with closing(open_readonly_sqlite(sqlite_path, cache_size=-65_536, mmap_size=536_870_912)) as c:
        raw_vs = c.execute(
            f"SELECT {','.join(_VER_COLS)} FROM versions ORDER BY seq_idx"
        ).fetchall()
        if bad := next((r[2] for r in raw_vs if r[2] not in ("BETA", "REL")), None):
            raise ValueError(f"Invalid version channel in {Path(sqlite_path).name}: {bad!r}")
        versions = [
            conv(dict(zip(_VER_COLS, r, strict=True)), bm.VersionRow, strict=False) for r in raw_vs
        ]
        q_loc = "SELECT locale, COUNT(*) FROM {} GROUP BY 1 ORDER BY 1"
        dist_loc, rec_loc = (
            {str(loc_m[int(k)]): int(n) for k, n in c.execute(q_loc.format(t))}
            for t in ("distinct_texts", "text_records")
        )
        rd_cnt, xl_cnt, xl_ref = map(int, next(c.execute(_BASE_COUNT_SQL)))
        cl: dict[str, dict[str, dict[str, dict[str, bm.ChangelogCountPair]]]] = {}
        q_cl = (
            "SELECT channel,locale,text_source,change_kind,SUM(kc),COUNT(*) FROM ("
            "SELECT channel,locale,text_source,change_kind,COUNT(*) AS kc "
            "FROM changelog_entries GROUP BY 1,2,3,4,old_doc_id,new_doc_id"
            ") GROUP BY 1,2,3,4 ORDER BY 1,2,3,4"
        )
        for ch_s, loc, src, kind, kc, gc in c.execute(q_cl):
            sd = cl.setdefault(str(ch_s), {}).setdefault(loc_m[int(loc)], {})
            sd.setdefault(src_m[int(src)], {})[str(kind)] = pair(groups=int(gc), keys=int(kc))
        xl_cl: dict[str, dict[str, dict[str, int]]] = {}
        q_xl = (
            "SELECT channel,locale,change_kind,COUNT(*) FROM excel_changelogs "
            "GROUP BY 1,2,3 ORDER BY 1,2,3"
        )
        for ch_s, loc, kind, n in c.execute(q_xl):
            xl_cl.setdefault(str(ch_s), {}).setdefault(loc_m[int(loc)], {})[str(kind)] = int(n)
        sr, dlg = c.execute(_SHARED_DLG_SQL).fetchall(), dict[bm.ct.Channel, bm.DialogueCounts]()
        q_k = "SELECT kind,COUNT(*) FROM dialogue_collections WHERE channel=? GROUP BY 1 ORDER BY 1"
        for idx, ch in enumerate(CHANNELS):
            by_k = {str(k): int(n) for k, n in c.execute(q_k, (ch,))}
            drow = next(c.execute(_DLG_COUNT_SQL, {"ch": ch}))
            v: dict[str, object] = dict(
                zip(_DLG_ALL, (*map(int, drow), *(int(r[idx]) for r in sr)), strict=True)
            )
            if (tot := sum(by_k.values())) or any(v[k] for k in _DLG_NONEMPTY):
                dlg[ch] = conv(
                    {**v, "collections": tot, "collections_by_kind": by_k}, bm.DialogueCounts
                )
        return versions, bm.BundleCounts(
            versions=len(versions),
            distinct_texts=sum(dist_loc.values()),
            distinct_texts_by_locale=dist_loc,
            text_records=sum(rec_loc.values()),
            text_records_by_locale=rec_loc,
            readable_titles=rd_cnt,
            excel_files=xl_cnt,
            text_excel_refs=xl_ref,
            changelog=cl,
            excel_changelogs=xl_cl or None,
            dialogue=dlg or None,
        )


def build_bundle_inspect_report(
    bundle_dir: str | Path,
    *,
    manifest: bm.Manifest,
    manifest_sha256: str,
    versions: list[bm.VersionRow],
    counts: bm.BundleCounts | None,
    checksums_ok: bool | None,
    checksum_errors: list[str],
) -> bm.BundleInspectReport:
    root, td = Path(bundle_dir).resolve(), bm.TANTIVY_DIRNAME
    rels = (bm.SQLITE_FILENAME, f"{td}/chs", f"{td}/en", bm.SCHEMAS_DIRNAME, bm.MANIFEST_FILENAME)
    sql, chs, en, sch, mf_sz = (_dir_size(root / p) for p in rels)
    return bm.BundleInspectReport(
        bundle_dir=str(root),
        manifest=manifest,
        manifest_sha256=manifest_sha256,
        versions=versions,
        counts=counts,
        schema_files=manifest_schema_files(manifest),
        total_size_bytes=sql + chs + en + sch + mf_sz,
        sqlite_size_bytes=sql,
        tantivy_chs_size_bytes=chs,
        tantivy_en_size_bytes=en,
        schemas_size_bytes=sch,
        checksums_ok=checksums_ok,
        checksum_errors=checksum_errors,
    )


def inspect_bundle(
    bundle_dir: str | Path,
    *,
    verify_checksums: bool = True,
    include_counts: bool = True,
    expected_manifest_sha256: str | None = None,
) -> bm.BundleInspectReport:
    root = Path(bundle_dir).resolve()
    mf, mf_sha = read_manifest_with_sha256(root, expected_manifest_sha256=expected_manifest_sha256)
    errs = verify_bundle_checksums(root, mf) if verify_checksums else []
    ok: bool | None = (not errs) if verify_checksums else None
    vers, counts = (
        read_sqlite_stats(root / bm.SQLITE_FILENAME)
        if include_counts and ok is not False
        else ([], None)
    )
    return build_bundle_inspect_report(
        root,
        manifest=mf,
        manifest_sha256=mf_sha,
        versions=vers,
        counts=counts,
        checksums_ok=ok,
        checksum_errors=errs,
    )
