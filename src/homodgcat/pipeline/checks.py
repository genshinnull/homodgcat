from __future__ import annotations

from collections import Counter
from pathlib import Path

import msgspec

from homodgcat.config.loader import load_substitutions
from homodgcat.config.models import DEFAULT_SUBSTITUTIONS_PATH
from homodgcat.core.types import LOCALES, Locale, TextSource
from homodgcat.sources.timeline import Snapshot, SnapshotTimeline
from homodgcat.text import extractors as te
from homodgcat.text.normalize import find_unmapped_realname_ids


class RealnameSample(msgspec.Struct, kw_only=True, frozen=True):
    version: str
    locale: Locale
    source: TextSource
    key: str
    text: str


class UnmappedRealname(msgspec.Struct, kw_only=True, frozen=True):
    id: str
    count: int
    samples: tuple[RealnameSample, ...] = ()


class SubstitutionCheckReport(msgspec.Struct, kw_only=True, frozen=True):
    ok: bool
    checked_versions: tuple[str, ...] = ()
    unmapped_realnames: tuple[UnmappedRealname, ...] = ()


def check_active_substitutions(
    timeline: SnapshotTimeline,
    *,
    substitutions_path: str | Path = DEFAULT_SUBSTITUTIONS_PATH,
    max_samples_per_locale: int = 3,
) -> SubstitutionCheckReport:
    if max_samples_per_locale < 1:
        raise ValueError("max_samples_per_locale must be >= 1")
    subs = load_substitutions(substitutions_path)
    counts: Counter[str] = Counter()
    samples: dict[tuple[str, Locale], list[RealnameSample]] = {}
    targets: list[tuple[Snapshot, bool]] = [(timeline.latest_rel, True)]
    if (beta := timeline.latest_beta) is not None:
        targets.append((beta, beta.readable_version != timeline.latest_rel.version))
    for snap, inc_read in targets:
        ver, rdr = snap.version.label, snap.primary_reader
        read_fn = (
            te.extract_readable_supplementary
            if snap.readable_is_supplementary
            else te.extract_readable_official
        )
        for loc in LOCALES:
            maps: list[tuple[TextSource, dict[str, str]]] = [
                ("TextMap", te.extract_textmap(rdr, loc, version_label=ver))
            ]
            if inc_read and snap.has_readable:
                maps.append(("Readable", read_fn(snap.readable_reader, loc, version_label=ver)))
            if snap.has_subtitle:
                maps.append(("Subtitle", te.extract_subtitle(rdr, loc, version_label=ver)))
            for src, raw_map in maps:
                for key, val in raw_map.items():
                    if "{REALNAME[" not in val:
                        continue
                    for rid in find_unmapped_realname_ids(val, locale=loc, substitutions=subs):
                        counts[rid] += 1
                        bkt = samples.setdefault((rid, loc), [])
                        if len(bkt) < max_samples_per_locale:
                            c = " ".join(val.split())
                            txt = c if len(c) <= 240 else c[:239] + "…"
                            s = RealnameSample(
                                version=ver, locale=loc, source=src, key=key, text=txt
                            )
                            bkt.append(s)
    unmapped = tuple(
        UnmappedRealname(
            id=rid,
            count=counts[rid],
            samples=tuple(s for loc in LOCALES for s in samples.get((rid, loc), ())),
        )
        for rid in sorted(counts, key=int)
    )
    return SubstitutionCheckReport(
        ok=not unmapped,
        checked_versions=tuple(s.version.label for s, _ in targets),
        unmapped_realnames=unmapped,
    )
