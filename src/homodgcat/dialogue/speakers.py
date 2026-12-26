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

_SPEAKER_NEEDS_NORM_RE = re.compile(
    r"[\ufeff\u200b\u200c\u200d\u2060\r\u00a0\t{<]|\\n|  | \n|\n\n\n"
)

type _Pair = tuple[str, str]
type _VMap = dict[tuple[str, int], tuple[dict[int, int], dict[int, int]]]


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
        self._chs, self._en, self._subs = raw_textmap_chs, raw_textmap_en, substitutions
        self._manual = {"CHS": manual_textmap_chs, "EN": manual_textmap_en}
        self._caches: dict[str, dict[str, str]] = {"CHS": {}, "EN": {}}
        self._hash_cache: dict[int, _Pair] = {}
        s = substitutions
        self.player_pair, self.mate_pair = (
            self._pair(s.talk_role(r, "CHS"), s.talk_role(r, "EN")) if s is not None else ("", "")
            for r in (TALK_ROLE_PLAYER, TALK_ROLE_MATE_AVATAR)
        )

    def _pair(self, chs: str | None, en: str | None) -> _Pair:
        return (self.normalize_string(chs, "CHS"), self.normalize_string(en, "EN"))

    def normalize_string(self, raw: str | None, locale: Locale) -> str:
        if not raw:
            return ""
        if (hit := (cache := self._caches[locale]).get(raw)) is not None:
            return hit
        if raw == raw.strip() and _SPEAKER_NEEDS_NORM_RE.search(raw) is None:
            cache[raw] = raw
            return raw
        m = self._manual[locale]
        n = normalize_text(raw, locale=locale, manual_textmap=m, substitutions=self._subs)
        cache[raw] = hit = n.text if n is not None else ""
        return hit

    def resolve_hash(self, text_hash: int | None) -> _Pair:
        if not text_hash:
            return ("", "")
        if (hit := self._hash_cache.get(text_hash)) is None:
            k = str(text_hash)
            hit = self._hash_cache[text_hash] = self._pair(self._chs.get(k), self._en.get(k))
        return hit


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
    tr = talk_role_id.strip() if isinstance(talk_role_id, str) else ""
    pid = int(tr) if is_ascii_int(tr) else None
    rt, rh, raw_p = talk_role_type, normalizer.resolve_hash, ("", "")
    if rt == TALK_ROLE_REMINDER:
        raw_p = rh(reminder_speaker_hash)
    elif rt in (TALK_ROLE_PLAYER, TALK_ROLE_MATE_AVATAR):
        raw_p = normalizer.player_pair if rt == TALK_ROLE_PLAYER else normalizer.mate_pair
    elif rt in (TALK_ROLE_NPC, TALK_ROLE_GADGET) and pid is not None:
        ent = (npcs if rt == TALK_ROLE_NPC else gadgets).get(pid)
        raw_p = rh(ent.name_hash) if ent is not None else ("", "")
    elif rt is None and tr and pid is None:
        raw_p = (normalizer.normalize_string(tr, "CHS"), "")
    p, o, t = (x if x[0] or x[1] else None for x in (raw_p, rh(role_name_hash), rh(title_hash)))
    pri = p or o or t
    ov = o if p is not None and o != pri else None
    rid = pid if pid and rt in (TALK_ROLE_NPC, TALK_ROLE_GADGET, None) else None
    return ResolvedLineSignals(pri, ov, t if t not in (pri, ov) else None, rt, tr or None, rid)


def _canonicalize_pairs(
    pairs: AbstractSet[_Pair], base: AbstractSet[_Pair] = frozenset()
) -> dict[_Pair, _Pair]:
    bi: dict[tuple[bool, int, str], list[_Pair]] = defaultdict(list)
    for is_b, src in ((True, base), (False, pairs)):
        for p in src:
            if p[0] and p[1]:
                bi[(is_b, 0, p[0])].append(p)
                bi[(is_b, 1, p[1])].append(p)
    out: dict[_Pair, _Pair] = {}
    for p in pairs:
        out[p] = p
        if bool(p[0]) != bool(p[1]):
            k = (int(not p[0]), p[0] or p[1])
            hits = bi.get((True, *k)) or (None if p in base else bi.get((False, *k)))
            if hits and len(hits) == 1:
                out[p] = hits[0]
    return out


def unify_speakers(
    line_signals: Sequence[ResolvedLineSignals],
    *,
    unique_signals: Iterable[ResolvedLineSignals] | None = None,
) -> tuple[list[dm.SpeakerRecord], list[UnifiedLineSpeakers]]:
    uniq = list(unique_signals) if unique_signals is not None else None
    src = line_signals if uniq is None else uniq
    canon = _canonicalize_pairs({p for s in src for p in (s.primary, s.override, s.title) if p})
    p2i = {p: i for i, p in enumerate(sorted(set(canon.values())), 1)}
    r2i = {p: p2i[c] for p, c in canon.items()}
    counts = tuple([0] * (len(p2i) + 1) for _ in range(3))
    rt, ri = defaultdict[int, set[str]](set), defaultdict[int, set[int]](set)

    def build(sig: ResolvedLineSignals, n: int) -> UnifiedLineSpeakers:
        p, o, t = (r2i[x] if x else None for x in (sig.primary, sig.override, sig.title))
        o, t = (None if o == p else o), (None if t in (p, o) else t)
        for b, sid in zip(counts, (p, o, t), strict=True):
            if sid is not None:
                b[sid] += n
        if p is not None and sig.talk_role_type:
            rt[p].add(sig.talk_role_type)
        if p is not None and sig.resolved_talk_role_id is not None:
            ri[p].add(sig.resolved_talk_role_id)
        return UnifiedLineSpeakers(p, o, t, sig.talk_role_type, sig.talk_role_id)

    if (
        uniq is not None
        and (idc := Counter(sids := list(map(id, line_signals)))).keys()
        <= (by_id := {id(s): s for s in uniq}).keys()
    ):
        m_id = {sid: build(by_id[sid], n) for sid, n in idc.items()}
        unified = list(map(m_id.__getitem__, sids))
    else:
        m = {s: build(s, n) for s, n in Counter(line_signals).items()}
        unified = list(map(m.__getitem__, line_signals))
    c0, c1, c2, sr = *counts, dm.SpeakerRecord
    return [
        sr(sid, c, e, tuple(sorted(rt[sid])), tuple(sorted(ri[sid])), c0[sid], c1[sid], c2[sid])
        for (c, e), sid in p2i.items()
    ], unified


def resolve_metadata_fallback_speakers(
    speakers: Sequence[dm.SpeakerRecord],
    metadata_speakers_by_collection: Mapping[str, AbstractSet[_Pair]],
) -> tuple[list[dm.SpeakerRecord], dict[str, tuple[int, ...]], dict[int, _Pair]]:
    out = list(speakers)
    p2i = {(r.name_chs, r.name_en): r.speaker_id for r in out}
    i2p = {r.speaker_id: (r.name_chs, r.name_en) for r in out}
    if not metadata_speakers_by_collection:
        return out, {}, i2p
    raw_p = {p for ps in metadata_speakers_by_collection.values() for p in ps if p[0] or p[1]}
    canon = _canonicalize_pairs(raw_p, p2i.keys())
    for nid, (c, e) in enumerate(sorted(set(canon.values()) - p2i.keys()), max(i2p, default=0) + 1):
        p2i[(c, e)], i2p[nid] = nid, (c, e)
        out.append(dm.SpeakerRecord(nid, c, e))
    return (
        out,
        {
            cid: tuple(ids)
            for cid, ps in metadata_speakers_by_collection.items()
            if (ids := sorted({p2i[canon[p]] for p in ps if p in canon}))
        },
        i2p,
    )


def _add_variants(vmap: _VMap, key: tuple[str, int], line: dm.DialogueLineRecord) -> None:
    for i, sid in enumerate((line.override_speaker_id, line.title_speaker_id)):
        if sid is not None:
            d = vmap.setdefault(key, ({}, {}))[i]
            d[sid] = d.get(sid, 0) + 1


def _finalize_counts[T](
    entries: Iterable[tuple[str, int, list[int]]],
    vmap: _VMap,
    fb: Mapping[str, Sequence[int]] | None,
    ctor: Callable[..., T],
    zeros: tuple[int, ...],
) -> list[T]:
    def mk(d: dict[int, int]) -> tuple[SpeakerVariantCount, ...]:
        return tuple(
            SpeakerVariantCount(speaker_id=s, line_count=-c)
            for c, s in sorted((-n, s) for s, n in d.items())
        )

    recs, seen = list[T](), set[tuple[str, int]]()
    for cid, sid, cnt in entries:
        seen.add(key := (cid, sid))
        ov, ti = (mk(v[0]), mk(v[1])) if (v := vmap.get(key)) else ((), ())
        recs.append(ctor(cid, sid, *cnt, False, ov, ti))
    for cid, sids in (fb or {}).items():
        for sid in sids:
            if (key := (cid, sid)) not in seen:
                seen.add(key)
                recs.append(ctor(cid, sid, *zeros, True, (), ()))
    return recs


def build_collection_speaker_counts(
    lines: Iterable[dm.DialogueLineRecord],
    *,
    voiced_line_ids: AbstractSet[int] | None = None,
    fallback_speaker_ids_by_collection: Mapping[str, Sequence[int]] | None = None,
) -> list[dm.CollectionSpeakerCountRecord]:
    by_coll: dict[str, dict[int, list[int]]] = {}
    vmap: _VMap = {}
    cur_b, cur_m, voiced = "", dict[int, list[int]](), voiced_line_ids
    for line in lines:
        if (sid := line.speaker_id) is None:
            continue
        if (b := line.collection_id) != cur_b:
            cur_b, cur_m = b, by_coll.setdefault(b, {})
        if (cnt := cur_m.get(sid)) is None:
            cur_m[sid] = cnt = [0, 0]
        cnt[0] += 1
        if voiced and line.line_id in voiced:
            cnt[1] += 1
        if line.override_speaker_id is not None or line.title_speaker_id is not None:
            _add_variants(vmap, (b, sid), line)
    ent = ((c, s, n) for c, m in by_coll.items() for s, n in m.items())
    fb = fallback_speaker_ids_by_collection
    recs = _finalize_counts(ent, vmap, fb, dm.CollectionSpeakerCountRecord, (0, 0))
    recs.sort(key=lambda r: (r.collection_id, r.is_metadata_fallback, -r.line_count, r.speaker_id))
    return recs


def build_changelog_speaker_counts(
    changed_lines: Iterable[tuple[dm.DialogueLineRecord, dm.DialogueChangelogLineRecord]],
    *,
    voiced_line_ids: AbstractSet[int] | None = None,
    fallback_speaker_ids_by_collection: Mapping[str, Sequence[int]] | None = None,
) -> list[dm.DialogueChangelogSpeakerRecord]:
    buckets: dict[tuple[str, int], list[int]] = {}
    vmap: _VMap = {}
    for line, cl in changed_lines:
        if (sid := line.speaker_id) is None:
            continue
        if (cnt := buckets.get(key := (line.collection_id, sid))) is None:
            buckets[key] = cnt = [0] * 6
        iv = int(bool(voiced_line_ids and line.line_id in voiced_line_ids))
        kinds = (cl.change_kind_chs, cl.change_kind_en)
        for i, k in enumerate(kinds):
            if k == "added":
                cnt[i] += 1
                cnt[i + 2] += iv
            elif k == "modified":
                cnt[i + 4] += 1
        if "added" in kinds:
            _add_variants(vmap, key, line)
    ent = ((c, s, n) for (c, s), n in buckets.items())
    fb = fallback_speaker_ids_by_collection
    recs = _finalize_counts(ent, vmap, fb, dm.DialogueChangelogSpeakerRecord, (0,) * 6)
    return sorted(recs, key=lambda r: (r.collection_id, r.speaker_id))
