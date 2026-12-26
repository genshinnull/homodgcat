from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from homodgcat.bundle.models import ChangelogEntryRow
from homodgcat.core.diff import compute_diff_blocks, encode_diff_json
from homodgcat.core.types import CHANNELS, LOCALES, TEXT_SOURCES, Channel, Locale, TextSource
from homodgcat.core.version import version_channel

type _SnapshotDocMap = Mapping[tuple[Locale, TextSource], Mapping[str, int]]


def _effective_base_snapshot(
    captured: Mapping[int, _SnapshotDocMap],
    channel: Channel,
    base_code: int,
    locales: tuple[Locale, ...],
) -> _SnapshotDocMap:
    base_snap = captured[base_code]
    earlier = sorted(
        (
            c
            for c in captured
            if c < base_code and (channel == "BETA" or version_channel(c) == "REL")
        ),
        reverse=True,
    )
    if not earlier:
        return base_snap
    return {
        **base_snap,
        **{
            pair: fb
            for loc in locales
            for src in TEXT_SOURCES
            if not base_snap.get(pair := (loc, src))
            and (fb := next((v for c in earlier if (v := captured[c].get(pair))), None)) is not None
        },
    }


def build_changelogs(
    *,
    captured_snapshots: Mapping[int, _SnapshotDocMap],
    latest_rel_code: int | None,
    previous_rel_code: int | None,
    latest_beta_code: int | None,
    previous_beta_base_code: int | None,
    distinct_text_by_doc_id: Mapping[int, str] | Sequence[str] | None = None,
    locales: tuple[Locale, ...] = LOCALES,
) -> list[ChangelogEntryRow]:
    get_text: Callable[[int], str | None] | None = None
    if isinstance(distinct_text_by_doc_id, Sequence):
        seq, seq_len = distinct_text_by_doc_id, len(distinct_text_by_doc_id)

        def _seq_get(i: int) -> str | None:
            return seq[i] if 1 <= i < seq_len else None

        get_text = _seq_get
    elif isinstance(distinct_text_by_doc_id, Mapping):
        get_text = distinct_text_by_doc_id.get

    entries: list[ChangelogEntryRow] = []
    append_entry, row_cls = entries.append, ChangelogEntryRow
    for channel, base_code, target_code in zip(
        CHANNELS,
        (previous_rel_code, previous_beta_base_code),
        (latest_rel_code, latest_beta_code),
        strict=True,
    ):
        if (
            base_code is None
            or target_code is None
            or base_code not in captured_snapshots
            or (target_snap := captured_snapshots.get(target_code)) is None
        ):
            continue
        base_snap = _effective_base_snapshot(captured_snapshots, channel, base_code, locales)
        for loc in locales:
            diff_cache: dict[tuple[int, int], str] = {}
            for src in TEXT_SOURCES:
                if not (target_keys := target_snap.get((loc, src))):
                    continue
                bget = (base_snap.get((loc, src)) or {}).get
                for text_key, new_id, old_id in sorted(
                    (k, d, p) for k, d in target_keys.items() if (p := bget(k)) != d
                ):
                    diff_json = ""
                    if old_id is not None and get_text is not None:
                        if (cached := diff_cache.get(pk := (old_id, new_id))) is None:
                            ot, nt = get_text(old_id), get_text(new_id)
                            cached = diff_cache[pk] = (
                                encode_diff_json(compute_diff_blocks(ot, nt, locale=loc))
                                if ot is not None and nt is not None
                                else ""
                            )
                        diff_json = cached
                    append_entry(
                        row_cls(
                            channel=channel,
                            locale=loc,
                            text_source=src,
                            text_key=text_key,
                            change_kind="added" if old_id is None else "modified",
                            old_doc_id=old_id,
                            new_doc_id=new_id,
                            diff_json=diff_json,
                        )
                    )
    return entries
