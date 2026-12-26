from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence

from homodgcat.bundle.models import ChangelogEntryRow
from homodgcat.core.diff import compute_diff_blocks, encode_diff_json
from homodgcat.core.types import LOCALES, TEXT_SOURCES, Channel, Locale, TextSource
from homodgcat.core.version import version_channel

type _SnapMap = Mapping[tuple[Locale, TextSource], Mapping[str, int]]


def build_changelogs(
    *,
    captured_snapshots: Mapping[int, _SnapMap],
    latest_rel_code: int | None,
    previous_rel_code: int | None,
    latest_beta_code: int | None,
    previous_beta_base_code: int | None,
    distinct_text_by_doc_id: Mapping[int, str] | Sequence[str] | None = None,
    locales: tuple[Locale, ...] = LOCALES,
    textmap_changed_keys: Mapping[tuple[int, Locale], Iterable[str]] | None = None,
) -> list[ChangelogEntryRow]:
    get_text: Callable[[int], str | None] | None = (
        (lambda i: distinct_text_by_doc_id[i] if 1 <= i < len(distinct_text_by_doc_id) else None)
        if isinstance(distinct_text_by_doc_id, Sequence)
        else distinct_text_by_doc_id.get
        if isinstance(distinct_text_by_doc_id, Mapping)
        else None
    )
    entries, row_cls, ckm = list[ChangelogEntryRow](), ChangelogEntryRow, textmap_changed_keys
    channel: Channel
    for channel, base_code, target_code in (
        ("REL", previous_rel_code, latest_rel_code),
        ("BETA", previous_beta_base_code, latest_beta_code),
    ):
        if (
            base_code is None
            or target_code is None
            or (base_snap := captured_snapshots.get(base_code)) is None
            or (target_snap := captured_snapshots.get(target_code)) is None
        ):
            continue
        earlier = sorted(
            (
                c
                for c in captured_snapshots
                if c < base_code and (channel == "BETA" or version_channel(c) == "REL")
            ),
            reverse=True,
        )
        for loc in locales:
            diff_cache: dict[tuple[int, int], str] = {}
            for src in TEXT_SOURCES:
                if not (target_keys := target_snap.get(pair := (loc, src))):
                    continue
                bkeys = base_snap.get(pair)
                ck = (
                    ckm.get((target_code, loc))
                    if src == "TextMap" and bkeys and ckm and (base_code, loc) in ckm
                    else None
                )
                if not bkeys:
                    bkeys = next((v for c in earlier if (v := captured_snapshots[c].get(pair))), {})
                bget = bkeys.get
                rows = (
                    (
                        (k, d, p)
                        for k in ck
                        if (d := target_keys.get(k)) is not None and (p := bget(k)) != d
                    )
                    if ck is not None
                    else ((k, d, p) for k, d in target_keys.items() if (p := bget(k)) != d)
                )
                for text_key, new_id, old_id in sorted(rows):
                    diff_json = ""
                    if old_id is not None and get_text is not None:
                        if (pk := (old_id, new_id)) not in diff_cache:
                            ot, nt = get_text(old_id), get_text(new_id)
                            diff_cache[pk] = (
                                encode_diff_json(compute_diff_blocks(ot, nt, locale=loc))
                                if ot is not None and nt is not None
                                else ""
                            )
                        diff_json = diff_cache[pk]
                    entries.append(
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
