from __future__ import annotations

from collections import Counter
from pathlib import Path

import msgspec

from homodgcat.config.loader import load_substitutions
from homodgcat.config.models import DEFAULT_SUBSTITUTIONS_PATH, SubstitutionTable
from homodgcat.core.types import LOCALES, Locale, TextSource
from homodgcat.sources.timeline import Snapshot, SnapshotTimeline
from homodgcat.text import extractors as text_extractors
from homodgcat.text.normalize import find_unmapped_realname_ids

_MAX_SAMPLE_CHARS = 240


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


def _truncate_sample(value: str) -> str:
    compact = " ".join(value.split())
    if len(compact) <= _MAX_SAMPLE_CHARS:
        return compact
    return compact[: _MAX_SAMPLE_CHARS - 1] + "…"


def _scan_mapping(
    raw_map: dict[str, str],
    *,
    version: str,
    locale: Locale,
    source: TextSource,
    substitutions: SubstitutionTable,
    counts: Counter[str],
    samples: dict[tuple[str, Locale], list[RealnameSample]],
    max_samples_per_locale: int,
) -> None:
    for key, value in raw_map.items():
        if "{REALNAME[" not in value:
            continue
        for realname_id in find_unmapped_realname_ids(
            value, locale=locale, substitutions=substitutions
        ):
            counts[realname_id] += 1
            bucket = samples.setdefault((realname_id, locale), [])
            if len(bucket) < max_samples_per_locale:
                bucket.append(
                    RealnameSample(
                        version=version,
                        locale=locale,
                        source=source,
                        key=key,
                        text=_truncate_sample(value),
                    )
                )


def _scan_snapshot(
    snapshot: Snapshot,
    *,
    include_readable: bool,
    substitutions: SubstitutionTable,
    counts: Counter[str],
    samples: dict[tuple[str, Locale], list[RealnameSample]],
    max_samples_per_locale: int,
) -> None:
    version = snapshot.version.label
    for locale in LOCALES:
        raw_textmap = text_extractors.extract_textmap(
            snapshot.primary_reader, locale, version_label=version
        )
        _scan_mapping(
            raw_textmap,
            version=version,
            locale=locale,
            source="TextMap",
            substitutions=substitutions,
            counts=counts,
            samples=samples,
            max_samples_per_locale=max_samples_per_locale,
        )
        if include_readable and snapshot.has_readable:
            extract_fn = (
                text_extractors.extract_readable_supplementary
                if snapshot.readable_is_supplementary
                else text_extractors.extract_readable_official
            )
            raw_readable = extract_fn(snapshot.readable_reader, locale, version_label=version)
            _scan_mapping(
                raw_readable,
                version=version,
                locale=locale,
                source="Readable",
                substitutions=substitutions,
                counts=counts,
                samples=samples,
                max_samples_per_locale=max_samples_per_locale,
            )
        if snapshot.has_subtitle:
            raw_subtitle = text_extractors.extract_subtitle(
                snapshot.primary_reader, locale, version_label=version
            )
            _scan_mapping(
                raw_subtitle,
                version=version,
                locale=locale,
                source="Subtitle",
                substitutions=substitutions,
                counts=counts,
                samples=samples,
                max_samples_per_locale=max_samples_per_locale,
            )


def check_active_substitutions(
    timeline: SnapshotTimeline,
    *,
    substitutions_path: str | Path = DEFAULT_SUBSTITUTIONS_PATH,
    max_samples_per_locale: int = 3,
) -> SubstitutionCheckReport:
    if max_samples_per_locale < 1:
        raise ValueError("max_samples_per_locale must be >= 1")
    substitutions = load_substitutions(substitutions_path)
    counts: Counter[str] = Counter()
    samples: dict[tuple[str, Locale], list[RealnameSample]] = {}
    targets: list[tuple[Snapshot, bool]] = [(timeline.latest_rel, True)]
    if timeline.latest_beta is not None:
        include_beta_readable = timeline.latest_beta.readable_version != timeline.latest_rel.version
        targets.append((timeline.latest_beta, include_beta_readable))
    for snapshot, include_readable in targets:
        _scan_snapshot(
            snapshot,
            include_readable=include_readable,
            substitutions=substitutions,
            counts=counts,
            samples=samples,
            max_samples_per_locale=max_samples_per_locale,
        )
    unmapped = tuple(
        UnmappedRealname(
            id=realname_id,
            count=counts[realname_id],
            samples=tuple(
                sample for locale in LOCALES for sample in samples.get((realname_id, locale), ())
            ),
        )
        for realname_id in sorted(counts, key=int)
    )
    return SubstitutionCheckReport(
        ok=not unmapped,
        checked_versions=tuple(snapshot.version.label for snapshot, _ in targets),
        unmapped_realnames=unmapped,
    )
