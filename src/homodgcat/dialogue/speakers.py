from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet

import msgspec

from homodgcat.bundle.models import SpeakerVariantCount
from homodgcat.config.models import SubstitutionTable
from homodgcat.core.types import TALK_ROLE_PLAYER, Locale, is_ascii_int
from homodgcat.dialogue import models as dm
from homodgcat.text.normalize import normalize_text

TALK_ROLE_NPC = "TALK_ROLE_NPC"
TALK_ROLE_GADGET = "TALK_ROLE_GADGET"
TALK_ROLE_MATE_AVATAR = "TALK_ROLE_MATE_AVATAR"
TALK_ROLE_REMINDER = "REMINDER"

_ENTITY_OR_NONE = (TALK_ROLE_NPC, TALK_ROLE_GADGET, None)
_SPEAKER_NEEDS_NORM_RE = re.compile(
    r"[\ufeff\u200b\u200c\u200d\u2060\r\u00a0\t{<]|\\n|  | \n|\n\n\n"
)

type _Pair = tuple[str, str]
type _VariantBuckets = dict[tuple[str, int], tuple[dict[int, int], dict[int, int]]]


class ResolvedLineSignals(msgspec.Struct, frozen=True, gc=False):
    primary: _Pair | None = None
    override: _Pair | None = None
    title: _Pair | None = None
    talk_role_type: str | None = None
    talk_role_id: str | None = None
    resolved_talk_role_id: int | None = None


class UnifiedLineSpeakers(msgspec.Struct, frozen=True, gc=False):
    speaker_id: int | None = None
    override_speaker_id: int | None = None
    title_speaker_id: int | None = None
    talk_role_type: str | None = None
    talk_role_id: str | None = None


class SpeakerNormalizer:
    def __init__(
        self,
        *,
        raw_textmap_chs: Mapping[str, str],
        raw_textmap_en: Mapping[str, str],
        manual_textmap_chs: Mapping[str, str] | None = None,
        manual_textmap_en: Mapping[str, str] | None = None,
        substitutions: SubstitutionTable | None = None,
    ) -> None:
        self._raw = {"CHS": raw_textmap_chs, "EN": raw_textmap_en}
        self._manual = {"CHS": manual_textmap_chs, "EN": manual_textmap_en}
        self._subs = substitutions
        self._caches: dict[str, dict[str, str]] = {"CHS": {}, "EN": {}}
        self._hash_cache: dict[int, _Pair] = {}
        self.player_pair, self.mate_pair = (
            self._pair(substitutions.talk_role(r, "CHS"), substitutions.talk_role(r, "EN"))
            if substitutions is not None
            else ("", "")
            for r in (TALK_ROLE_PLAYER, TALK_ROLE_MATE_AVATAR)
        )

    def _pair(self, chs: str | None, en: str | None) -> _Pair:
        return (self.normalize_string(chs, "CHS"), self.normalize_string(en, "EN"))

    def normalize_string(self, raw: str | None, locale: Locale) -> str:
        if not raw:
            return ""
        cache = self._caches[locale]
        if (cached := cache.get(raw)) is None:
            if raw == raw.strip() and _SPEAKER_NEEDS_NORM_RE.search(raw) is None:
                cached = raw
            else:
                norm = normalize_text(
                    raw,
                    locale=locale,
                    manual_textmap=self._manual[locale],
                    substitutions=self._subs,
                )
                cached = norm.text if norm is not None else ""
            cache[raw] = cached
        return cached

    def resolve_hash(self, text_hash: int | None) -> _Pair:
        if not text_hash:
            return ("", "")
        if (cached := self._hash_cache.get(text_hash)) is None:
            k = str(text_hash)
            self._hash_cache[text_hash] = cached = self._pair(
                self._raw["CHS"].get(k), self._raw["EN"].get(k)
            )
        return cached


def _nonempty(pair: _Pair) -> _Pair | None:
    return pair if pair[0] or pair[1] else None


def resolve_line_signals(
    normalizer: SpeakerNormalizer,
    npcs: Mapping[int, dm.RawNpc],
    gadgets: Mapping[int, dm.RawGadget],
    talk_role_type: str | None,
    talk_role_id: str | None,
    role_name_hash: int | None = None,
    title_hash: int | None = None,
    reminder_speaker_hash: int | None = None,
) -> ResolvedLineSignals:
    trimmed = talk_role_id.strip() if isinstance(talk_role_id, str) else ""
    parsed_id = int(trimmed) if is_ascii_int(trimmed) else None
    raw_primary: _Pair = ("", "")
    if talk_role_type == TALK_ROLE_REMINDER and reminder_speaker_hash:
        raw_primary = normalizer.resolve_hash(reminder_speaker_hash)
    elif talk_role_type == TALK_ROLE_PLAYER:
        raw_primary = normalizer.player_pair
    elif talk_role_type == TALK_ROLE_MATE_AVATAR:
        raw_primary = normalizer.mate_pair
    elif talk_role_type in (TALK_ROLE_NPC, TALK_ROLE_GADGET) and parsed_id is not None:
        ent = (npcs if talk_role_type == TALK_ROLE_NPC else gadgets).get(parsed_id)
        raw_primary = normalizer.resolve_hash(ent.name_hash) if ent is not None else ("", "")
    elif talk_role_type is None and trimmed and parsed_id is None:
        raw_primary = (normalizer.normalize_string(trimmed, "CHS"), "")

    p_sig = _nonempty(raw_primary)
    o_sig = _nonempty(normalizer.resolve_hash(role_name_hash))
    t_sig = _nonempty(normalizer.resolve_hash(title_hash))
    primary = p_sig or o_sig or t_sig
    override = o_sig if p_sig is not None and o_sig != primary else None
    return ResolvedLineSignals(
        primary,
        override,
        t_sig if t_sig not in (primary, override) else None,
        talk_role_type,
        trimmed or None,
        parsed_id if parsed_id and talk_role_type in _ENTITY_OR_NONE else None,
    )


def _canonicalize_pairs(
    pairs: AbstractSet[_Pair], base_pairs: AbstractSet[_Pair] = frozenset()
) -> dict[_Pair, _Pair]:
    bi: dict[tuple[bool, int, str], list[_Pair]] = defaultdict(list)
    for is_base, src in ((True, base_pairs), (False, pairs)):
        for pair in src:
            if pair[0] and pair[1]:
                bi[(is_base, 0, pair[0])].append(pair)
                bi[(is_base, 1, pair[1])].append(pair)

    def resolve(pair: _Pair) -> _Pair:
        chs, en = pair
        if bool(chs) == bool(en):
            return pair
        idx, key = (0, chs) if chs else (1, en)
        hits = bi.get((True, idx, key)) or (
            None if pair in base_pairs else bi.get((False, idx, key))
        )
        return hits[0] if hits and len(hits) == 1 else pair

    return {pair: resolve(pair) for pair in pairs}


def unify_speakers(
    line_signals: Sequence[ResolvedLineSignals],
    *,
    unique_signals: Iterable[ResolvedLineSignals] | None = None,
) -> tuple[list[dm.SpeakerRecord], list[UnifiedLineSpeakers]]:
    unique_list = list(unique_signals) if unique_signals is not None else None
    observed = {
        p
        for sig in (unique_list if unique_list is not None else line_signals)
        for p in (sig.primary, sig.override, sig.title)
        if p is not None
    }
    canon = _canonicalize_pairs(observed)
    pair_to_id = {p: i for i, p in enumerate(sorted(set(canon.values())), 1)}
    raw_to_id = {p: pair_to_id[c] for p, c in canon.items()}
    slots = len(pair_to_id) + 1
    counts = ([0] * slots, [0] * slots, [0] * slots)
    role_types, role_ids = defaultdict[int, set[str]](set), defaultdict[int, set[int]](set)

    def build_entry(sig: ResolvedLineSignals, count: int) -> UnifiedLineSpeakers:
        pid, oid, tid = (
            raw_to_id[p] if p is not None else None for p in (sig.primary, sig.override, sig.title)
        )
        oid = None if oid == pid else oid
        tid = None if tid in (pid, oid) else tid
        for b, sid in zip(counts, (pid, oid, tid), strict=True):
            if sid is not None:
                b[sid] += count
        if pid is not None:
            if sig.talk_role_type:
                role_types[pid].add(sig.talk_role_type)
            if sig.resolved_talk_role_id is not None:
                role_ids[pid].add(sig.resolved_talk_role_id)
        return UnifiedLineSpeakers(pid, oid, tid, sig.talk_role_type, sig.talk_role_id)

    unified: list[UnifiedLineSpeakers] | None = None
    if unique_list is not None:
        by_id = {id(s): s for s in unique_list}
        sig_ids = list(map(id, line_signals))
        if (id_counts := Counter(sig_ids)).keys() <= by_id.keys():
            mapped_id = {sid: build_entry(by_id[sid], n) for sid, n in id_counts.items()}
            unified = list(map(mapped_id.__getitem__, sig_ids))
    if unified is None:
        mapped = {s: build_entry(s, n) for s, n in Counter(line_signals).items()}
        unified = list(map(mapped.__getitem__, line_signals))
    recs = [
        dm.SpeakerRecord(
            sid,
            chs,
            en,
            tuple(sorted(role_types.get(sid, ()))),
            tuple(sorted(role_ids.get(sid, ()))),
            counts[0][sid],
            counts[1][sid],
            counts[2][sid],
        )
        for (chs, en), sid in pair_to_id.items()
    ]
    return recs, unified


def _to_variants(
    variants: _VariantBuckets, key: tuple[str, int], slot: int
) -> tuple[SpeakerVariantCount, ...]:
    if (pair := variants.get(key)) is None or not (counts := pair[slot]):
        return ()
    return tuple(
        SpeakerVariantCount(speaker_id=sid, line_count=n)
        for sid, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    )


def _record_variants(
    variants: _VariantBuckets, key: tuple[str, int], line: dm.DialogueLineRecord
) -> None:
    ov_d, ti_d = variants.setdefault(key, ({}, {}))
    if (ov := line.override_speaker_id) is not None:
        ov_d[ov] = ov_d.get(ov, 0) + 1
    if (ti := line.title_speaker_id) is not None:
        ti_d[ti] = ti_d.get(ti, 0) + 1


def _with_fallbacks[T](
    records: list[T],
    existing: set[tuple[str, int]],
    fallback_ids: Mapping[str, Sequence[int]] | None,
    make_record: Callable[[str, int], T],
) -> list[T]:
    if fallback_ids:
        for cid, sids in fallback_ids.items():
            for sid in sids:
                if (key := (cid, sid)) not in existing:
                    existing.add(key)
                    records.append(make_record(cid, sid))
    return records


def resolve_metadata_fallback_speakers(
    speakers: Sequence[dm.SpeakerRecord],
    metadata_speakers_by_collection: Mapping[str, AbstractSet[_Pair]],
) -> tuple[list[dm.SpeakerRecord], dict[str, tuple[int, ...]], dict[int, _Pair]]:
    out = list(speakers)
    pair_to_id = {(r.name_chs, r.name_en): r.speaker_id for r in out}
    id_to_pair = {r.speaker_id: (r.name_chs, r.name_en) for r in out}
    if not metadata_speakers_by_collection:
        return out, {}, id_to_pair
    canon = _canonicalize_pairs(
        {p for ps in metadata_speakers_by_collection.values() for p in ps if p[0] or p[1]},
        pair_to_id.keys(),
    )
    next_id = max(id_to_pair, default=0) + 1
    for pair in sorted(set(canon.values()) - pair_to_id.keys()):
        pair_to_id[pair], id_to_pair[next_id] = next_id, pair
        out.append(dm.SpeakerRecord(next_id, pair[0], pair[1]))
        next_id += 1
    fb_ids = {
        cid: tuple(ids)
        for cid, ps in metadata_speakers_by_collection.items()
        if (ids := sorted({pair_to_id[canon[p]] for p in ps if p in canon}))
    }
    return out, fb_ids, id_to_pair


def build_collection_speaker_counts(
    lines: Iterable[dm.DialogueLineRecord],
    *,
    voiced_line_ids: AbstractSet[int] | None = None,
    fallback_speaker_ids_by_collection: Mapping[str, Sequence[int]] | None = None,
) -> list[dm.CollectionSpeakerCountRecord]:
    by_coll: dict[str, dict[int, list[int]]] = {}
    variants: _VariantBuckets = {}
    cur_bucket: str | None = None
    cur_map: dict[int, list[int]] = {}
    for line in lines:
        if (sid := line.speaker_id) is None:
            continue
        if (bucket := line.collection_id) != cur_bucket:
            cur_bucket, cur_map = bucket, by_coll.setdefault(bucket, {})
        if (cnt := cur_map.get(sid)) is None:
            cur_map[sid] = cnt = [0, 0]
        cnt[0] += 1
        if voiced_line_ids is not None and line.line_id in voiced_line_ids:
            cnt[1] += 1
        if line.override_speaker_id is not None or line.title_speaker_id is not None:
            _record_variants(variants, (bucket, sid), line)
    recs = [
        dm.CollectionSpeakerCountRecord(
            cid,
            sid,
            cnt[0],
            cnt[1],
            False,
            _to_variants(variants, (cid, sid), 0),
            _to_variants(variants, (cid, sid), 1),
        )
        for cid, counts in by_coll.items()
        for sid, cnt in counts.items()
    ]
    _with_fallbacks(
        recs,
        {(cid, sid) for cid, counts in by_coll.items() for sid in counts},
        fallback_speaker_ids_by_collection,
        lambda cid, sid: dm.CollectionSpeakerCountRecord(cid, sid, 0, 0, True),
    )
    recs.sort(key=lambda r: (r.collection_id, r.is_metadata_fallback, -r.line_count, r.speaker_id))
    return recs


def build_changelog_speaker_counts(
    changed_lines: Iterable[tuple[dm.DialogueLineRecord, dm.DialogueChangelogLineRecord]],
    *,
    voiced_line_ids: AbstractSet[int] | None = None,
    fallback_speaker_ids_by_collection: Mapping[str, Sequence[int]] | None = None,
) -> list[dm.DialogueChangelogSpeakerRecord]:
    buckets: dict[tuple[str, int], list[int]] = {}
    variants: _VariantBuckets = {}
    for line, cl in changed_lines:
        if (sid := line.speaker_id) is None:
            continue
        key = (line.collection_id, sid)
        if (cnt := buckets.get(key)) is None:
            buckets[key] = cnt = [0, 0, 0, 0, 0, 0]
        iv, is_add = int(voiced_line_ids is not None and line.line_id in voiced_line_ids), False
        for i, k in enumerate((cl.change_kind_chs, cl.change_kind_en)):
            if k == "added":
                cnt[i] += 1
                cnt[i + 2] += iv
                is_add = True
            elif k == "modified":
                cnt[i + 4] += 1
        if is_add and (line.override_speaker_id is not None or line.title_speaker_id is not None):
            _record_variants(variants, key, line)
    recs = [
        dm.DialogueChangelogSpeakerRecord(
            cid,
            sid,
            *c,
            False,
            _to_variants(variants, (cid, sid), 0),
            _to_variants(variants, (cid, sid), 1),
        )
        for (cid, sid), c in buckets.items()
    ]
    _with_fallbacks(
        recs,
        set(buckets),
        fallback_speaker_ids_by_collection,
        lambda cid, sid: dm.DialogueChangelogSpeakerRecord(cid, sid, is_metadata_fallback=True),
    )
    recs.sort(key=lambda r: (r.collection_id, r.speaker_id))
    return recs
