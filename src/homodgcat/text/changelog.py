from __future__ import annotations

from collections.abc import Mapping

from homodgcat.bundle.models import ChangelogEntryRow
from homodgcat.core.diff import compute_diff_blocks, encode_diff_json
from homodgcat.core.types import CHANNELS, LOCALES, TEXT_SOURCES, Channel, Locale, TextSource
from homodgcat.core.version import version_channel

type SnapshotDocMap = Mapping[tuple[Locale, TextSource], Mapping[str, int]]


def build_channel_changelog(
    *,
    channel: Channel,
    base_snapshot: SnapshotDocMap,
    target_snapshot: SnapshotDocMap,
    distinct_text_by_doc_id: Mapping[int, str] | None = None,
    locales: tuple[Locale, ...] = LOCALES,
) -> list[ChangelogEntryRow]:
    entries: list[ChangelogEntryRow] = []
    append_entry = entries.append
    row_cls = ChangelogEntryRow
    for locale in locales:
        diff_cache: dict[tuple[int, int], str] = {}
        for text_source in TEXT_SOURCES:
            base_keys = base_snapshot.get((locale, text_source))
            target_keys = target_snapshot.get((locale, text_source))
            if not target_keys:
                continue
            if not base_keys:
                for text_key in sorted(target_keys):
                    append_entry(
                        row_cls(
                            channel=channel,
                            locale=locale,
                            text_source=text_source,
                            text_key=text_key,
                            change_kind="added",
                            old_doc_id=None,
                            new_doc_id=target_keys[text_key],
                            diff_json="",
                        )
                    )
                continue
            base_get = base_keys.get
            changed = [
                (key, doc_id, prev_id)
                for key, doc_id in target_keys.items()
                if (prev_id := base_get(key)) != doc_id
            ]
            if not changed:
                continue
            changed.sort()
            for text_key, new_doc_id, old_doc_id in changed:
                diff_json = ""
                if old_doc_id is not None and distinct_text_by_doc_id is not None:
                    pair_key = (old_doc_id, new_doc_id)
                    if (cached := diff_cache.get(pair_key)) is None:
                        old_text = distinct_text_by_doc_id.get(old_doc_id)
                        new_text = distinct_text_by_doc_id.get(new_doc_id)
                        cached = diff_cache[pair_key] = (
                            encode_diff_json(compute_diff_blocks(old_text, new_text, locale=locale))
                            if old_text is not None and new_text is not None
                            else ""
                        )
                    diff_json = cached
                append_entry(
                    row_cls(
                        channel=channel,
                        locale=locale,
                        text_source=text_source,
                        text_key=text_key,
                        change_kind="added" if old_doc_id is None else "modified",
                        old_doc_id=old_doc_id,
                        new_doc_id=new_doc_id,
                        diff_json=diff_json,
                    )
                )
    return entries


def _effective_base_snapshot(
    captured_snapshots: Mapping[int, SnapshotDocMap],
    channel: Channel,
    base_code: int,
    locales: tuple[Locale, ...] = LOCALES,
) -> SnapshotDocMap:
    base_snapshot = captured_snapshots[base_code]
    earlier_codes = sorted(
        (
            code
            for code in captured_snapshots
            if code < base_code and (channel == "BETA" or version_channel(code) == "REL")
        ),
        reverse=True,
    )
    if not earlier_codes:
        return base_snapshot
    resolved: dict[tuple[Locale, TextSource], Mapping[str, int]] = dict(base_snapshot)
    for locale in locales:
        for text_source in TEXT_SOURCES:
            pair = (locale, text_source)
            if resolved.get(pair):
                continue
            for fallback_code in earlier_codes:
                if fallback_map := captured_snapshots[fallback_code].get(pair):
                    resolved[pair] = fallback_map
                    break
    return resolved


def build_changelogs(
    *,
    captured_snapshots: Mapping[int, SnapshotDocMap],
    latest_rel_code: int | None,
    previous_rel_code: int | None,
    latest_beta_code: int | None,
    previous_beta_base_code: int | None,
    distinct_text_by_doc_id: Mapping[int, str] | None = None,
    locales: tuple[Locale, ...] = LOCALES,
) -> list[ChangelogEntryRow]:
    entries: list[ChangelogEntryRow] = []
    for channel, base_code, target_code in zip(
        CHANNELS,
        (previous_rel_code, previous_beta_base_code),
        (latest_rel_code, latest_beta_code),
        strict=True,
    ):
        if (
            base_code is not None
            and target_code is not None
            and base_code in captured_snapshots
            and (target_snapshot := captured_snapshots.get(target_code)) is not None
        ):
            base_snapshot = _effective_base_snapshot(
                captured_snapshots, channel, base_code, locales=locales
            )
            entries.extend(
                build_channel_changelog(
                    channel=channel,
                    base_snapshot=base_snapshot,
                    target_snapshot=target_snapshot,
                    distinct_text_by_doc_id=distinct_text_by_doc_id,
                    locales=locales,
                )
            )
    return entries
