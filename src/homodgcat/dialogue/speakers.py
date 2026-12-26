from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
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


class ResolvedLineSignals(msgspec.Struct, kw_only=True, frozen=True, gc=False):
    primary: tuple[str, str] | None = None
    override: tuple[str, str] | None = None
    title: tuple[str, str] | None = None
    talk_role_type: str | None = None
    talk_role_id: str | None = None
    resolved_talk_role_id: int | None = None


class UnifiedLineSpeakers(msgspec.Struct, kw_only=True, frozen=True, gc=False):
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
        self._raw_textmap_chs = raw_textmap_chs
        self._raw_textmap_en = raw_textmap_en
        self._manual_textmap_chs = manual_textmap_chs
        self._manual_textmap_en = manual_textmap_en
        self._substitutions = substitutions
        self._cache_chs: dict[str, str] = {}
        self._cache_en: dict[str, str] = {}
        self._hash_cache: dict[int, tuple[str, str]] = {}
        self.player_pair = self._role_pair(TALK_ROLE_PLAYER)
        self.mate_pair = self._role_pair(TALK_ROLE_MATE_AVATAR)

    def _role_pair(self, role: str) -> tuple[str, str]:
        if self._substitutions is None:
            return ("", "")
        return (
            self.normalize_string(self._substitutions.talk_role(role, "CHS"), "CHS"),
            self.normalize_string(self._substitutions.talk_role(role, "EN"), "EN"),
        )

    def normalize_string(self, raw: str | None, locale: Locale) -> str:
        if not raw:
            return ""
        cache = self._cache_chs if locale == "CHS" else self._cache_en
        if (cached := cache.get(raw)) is not None:
            return cached
        if (
            not raw[0].isspace()
            and not raw[-1].isspace()
            and _SPEAKER_NEEDS_NORM_RE.search(raw) is None
        ):
            cache[raw] = raw
            return raw
        normalized = normalize_text(
            raw,
            locale=locale,
            manual_textmap=self._manual_textmap_chs if locale == "CHS" else self._manual_textmap_en,
            substitutions=self._substitutions,
        )
        value = normalized.text if normalized is not None else ""
        cache[raw] = value
        return value

    def resolve_hash(self, text_hash: int | None) -> tuple[str, str]:
        if not text_hash:
            return ("", "")
        if (cached := self._hash_cache.get(text_hash)) is not None:
            return cached
        key = str(text_hash)
        raw_chs = self._raw_textmap_chs.get(key)
        raw_en = self._raw_textmap_en.get(key)
        pair = (
            self.normalize_string(raw_chs, "CHS") if raw_chs else "",
            self.normalize_string(raw_en, "EN") if raw_en else "",
        )
        self._hash_cache[text_hash] = pair
        return pair


def _nonempty(pair: tuple[str, str]) -> tuple[str, str] | None:
    return pair if (pair[0] or pair[1]) else None


def resolve_line_signals(
    *,
    normalizer: SpeakerNormalizer,
    npcs: Mapping[int, dm.RawNpc],
    gadgets: Mapping[int, dm.RawGadget],
    talk_role_type: str | None,
    talk_role_id: str | None,
    role_name_hash: int | None = None,
    title_hash: int | None = None,
    reminder_speaker_hash: int | None = None,
) -> ResolvedLineSignals:
    trimmed_id = talk_role_id.strip() if isinstance(talk_role_id, str) else ""
    parsed_id = int(trimmed_id) if is_ascii_int(trimmed_id) else None
    resolved_role_id = (
        parsed_id
        if parsed_id is not None
        and parsed_id > 0
        and talk_role_type in (TALK_ROLE_NPC, TALK_ROLE_GADGET, None)
        else None
    )

    primary_signal: tuple[str, str] | None = None
    if talk_role_type == TALK_ROLE_REMINDER and reminder_speaker_hash:
        primary_signal = _nonempty(normalizer.resolve_hash(reminder_speaker_hash))
    elif talk_role_type == TALK_ROLE_PLAYER:
        primary_signal = _nonempty(normalizer.player_pair)
    elif talk_role_type == TALK_ROLE_MATE_AVATAR:
        primary_signal = _nonempty(normalizer.mate_pair)
    elif talk_role_type in (TALK_ROLE_NPC, TALK_ROLE_GADGET) and parsed_id is not None:
        entity: dm.RawNpc | dm.RawGadget | None = (
            npcs.get(parsed_id) if talk_role_type == TALK_ROLE_NPC else gadgets.get(parsed_id)
        )
        if entity is not None and entity.name_hash:
            primary_signal = _nonempty(normalizer.resolve_hash(entity.name_hash))
    elif (
        talk_role_type is None
        and trimmed_id
        and parsed_id is None
        and (normalized_literal := normalizer.normalize_string(trimmed_id, "CHS"))
    ):
        primary_signal = (normalized_literal, "")

    override_signal = _nonempty(normalizer.resolve_hash(role_name_hash)) if role_name_hash else None
    title_signal = _nonempty(normalizer.resolve_hash(title_hash)) if title_hash else None
    if primary_signal is not None:
        primary = primary_signal
        override = override_signal if override_signal != primary_signal else None
        title = title_signal if title_signal not in (primary, override) else None
    else:
        primary = override_signal if override_signal is not None else title_signal
        override = None
        title = title_signal if (override_signal is not None and title_signal != primary) else None
    return ResolvedLineSignals(
        primary=primary,
        override=override,
        title=title,
        talk_role_type=talk_role_type,
        talk_role_id=trimmed_id or None,
        resolved_talk_role_id=resolved_role_id,
    )


def unify_speakers(
    line_signals: Sequence[ResolvedLineSignals],
    *,
    unique_signals: Iterable[ResolvedLineSignals] | None = None,
) -> tuple[list[dm.SpeakerRecord], list[UnifiedLineSpeakers]]:
    unique_list = list(unique_signals) if unique_signals is not None else None
    source: Iterable[ResolvedLineSignals] = unique_list if unique_list is not None else line_signals
    observed = {
        pair
        for signal in source
        for pair in (signal.primary, signal.override, signal.title)
        if pair is not None
    }

    bilingual_by_chs: dict[str, list[tuple[str, str]]] = defaultdict(list)
    bilingual_by_en: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for pair in observed:
        if pair[0] and pair[1]:
            bilingual_by_chs[pair[0]].append(pair)
            bilingual_by_en[pair[1]].append(pair)

    canonical_of: dict[tuple[str, str], tuple[str, str]] = {}
    for pair in observed:
        chs, en = pair
        matches = (
            bilingual_by_chs.get(chs)
            if chs and not en
            else bilingual_by_en.get(en)
            if en and not chs
            else None
        )
        canonical_of[pair] = matches[0] if matches and len(matches) == 1 else pair

    canonical_pairs = sorted(set(canonical_of.values()))
    pair_to_id = {pair: idx for idx, pair in enumerate(canonical_pairs, start=1)}
    raw_to_id = {pair: pair_to_id[canonical] for pair, canonical in canonical_of.items()}

    slot_count = len(canonical_pairs) + 1
    line_counts = [0] * slot_count
    override_counts = [0] * slot_count
    title_counts = [0] * slot_count
    role_types_by_id: dict[int, set[str]] = defaultdict(set)
    role_ids_by_id: dict[int, set[int]] = defaultdict(set)

    def build_entry(signal: ResolvedLineSignals, count: int) -> UnifiedLineSpeakers:
        primary_id = raw_to_id[signal.primary] if signal.primary is not None else None
        override_id = raw_to_id[signal.override] if signal.override is not None else None
        title_id = raw_to_id[signal.title] if signal.title is not None else None
        if override_id == primary_id:
            override_id = None
        if title_id in (primary_id, override_id):
            title_id = None
        if primary_id is not None:
            line_counts[primary_id] += count
            if signal.talk_role_type:
                role_types_by_id[primary_id].add(signal.talk_role_type)
            if signal.resolved_talk_role_id is not None:
                role_ids_by_id[primary_id].add(signal.resolved_talk_role_id)
        if override_id is not None:
            override_counts[override_id] += count
        if title_id is not None:
            title_counts[title_id] += count
        return UnifiedLineSpeakers(
            speaker_id=primary_id,
            override_speaker_id=override_id,
            title_speaker_id=title_id,
            talk_role_type=signal.talk_role_type,
            talk_role_id=signal.talk_role_id,
        )

    if unique_list is not None:
        by_id = {id(signal): signal for signal in unique_list}
        sig_ids = list(map(id, line_signals))
        id_counts = Counter(sig_ids)
        if id_counts.keys() <= by_id.keys():
            id_to_unified = {sid: build_entry(by_id[sid], cnt) for sid, cnt in id_counts.items()}
            unified = list(map(id_to_unified.__getitem__, sig_ids))
        else:
            sig_counts = Counter(line_signals)
            sig_to_unified = {
                signal: build_entry(signal, cnt) for signal, cnt in sig_counts.items()
            }
            unified = list(map(sig_to_unified.__getitem__, line_signals))
    else:
        sig_counts = Counter(line_signals)
        sig_to_unified = {signal: build_entry(signal, cnt) for signal, cnt in sig_counts.items()}
        unified = list(map(sig_to_unified.__getitem__, line_signals))

    speakers = [
        dm.SpeakerRecord(
            speaker_id=speaker_id,
            name_chs=pair[0],
            name_en=pair[1],
            talk_role_types=tuple(sorted(role_types_by_id.get(speaker_id, ()))),
            talk_role_ids=tuple(sorted(role_ids_by_id.get(speaker_id, ()))),
            line_count=line_counts[speaker_id],
            override_line_count=override_counts[speaker_id],
            title_line_count=title_counts[speaker_id],
        )
        for pair, speaker_id in pair_to_id.items()
    ]
    return speakers, unified


def _to_variants(counts: Mapping[int, int] | None) -> tuple[SpeakerVariantCount, ...]:
    if not counts:
        return ()
    return tuple(
        SpeakerVariantCount(speaker_id=speaker_id, line_count=count)
        for speaker_id, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    )


def _accumulate_counts(
    lines: Iterable[dm.DialogueLineRecord],
    *,
    voiced_line_ids: AbstractSet[int] | None = None,
) -> tuple[
    dict[str, dict[int, int]],
    dict[str, dict[int, int]],
    dict[tuple[str, int], dict[int, int]],
    dict[tuple[str, int], dict[int, int]],
]:
    primary_counts: dict[str, dict[int, int]] = {}
    voiced_counts: dict[str, dict[int, int]] = {}
    override_counts: dict[tuple[str, int], dict[int, int]] = {}
    title_counts: dict[tuple[str, int], dict[int, int]] = {}
    has_voiced = voiced_line_ids is not None
    cur_bucket: str | None = None
    cur_primary: dict[int, int] = {}
    cur_voiced: dict[int, int] = {}
    for line in lines:
        if (speaker_id := line.speaker_id) is None:
            continue
        bucket = line.collection_id
        if bucket != cur_bucket:
            cur_bucket = bucket
            if (p_dict := primary_counts.get(bucket)) is None:
                p_dict = dict[int, int]()
                v_dict = dict[int, int]()
                primary_counts[bucket] = p_dict
                voiced_counts[bucket] = v_dict
            else:
                v_dict = voiced_counts[bucket]
            cur_primary = p_dict
            cur_voiced = v_dict
        cur_primary[speaker_id] = cur_primary.get(speaker_id, 0) + 1
        if has_voiced and line.line_id in voiced_line_ids:
            cur_voiced[speaker_id] = cur_voiced.get(speaker_id, 0) + 1
        if (ov_id := line.override_speaker_id) is not None:
            ov_key = (bucket, speaker_id)
            if (ov_d := override_counts.get(ov_key)) is None:
                override_counts[ov_key] = {ov_id: 1}
            else:
                ov_d[ov_id] = ov_d.get(ov_id, 0) + 1
        if (ti_id := line.title_speaker_id) is not None:
            ti_key = (bucket, speaker_id)
            if (ti_d := title_counts.get(ti_key)) is None:
                title_counts[ti_key] = {ti_id: 1}
            else:
                ti_d[ti_id] = ti_d.get(ti_id, 0) + 1
    return primary_counts, voiced_counts, override_counts, title_counts


def canonicalize_speaker_pairs(
    real_pairs: AbstractSet[tuple[str, str]],
    fallback_pairs: AbstractSet[tuple[str, str]],
) -> tuple[dict[tuple[str, str], tuple[str, str]], dict[tuple[str, str], tuple[str, str]]]:
    real_bi_chs: dict[str, list[tuple[str, str]]] = defaultdict(list)
    real_bi_en: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for pair in real_pairs:
        if pair[0] and pair[1]:
            real_bi_chs[pair[0]].append(pair)
            real_bi_en[pair[1]].append(pair)

    real_canonical: dict[tuple[str, str], tuple[str, str]] = {}
    for pair in real_pairs:
        chs, en = pair
        matches = (
            real_bi_chs.get(chs)
            if chs and not en
            else real_bi_en.get(en)
            if en and not chs
            else None
        )
        real_canonical[pair] = matches[0] if matches and len(matches) == 1 else pair

    fb_bi_chs: dict[str, list[tuple[str, str]]] = defaultdict(list)
    fb_bi_en: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for pair in fallback_pairs:
        if pair[0] and pair[1]:
            fb_bi_chs[pair[0]].append(pair)
            fb_bi_en[pair[1]].append(pair)

    fallback_canonical: dict[tuple[str, str], tuple[str, str]] = {}
    for pair in fallback_pairs:
        if pair in real_canonical:
            fallback_canonical[pair] = real_canonical[pair]
            continue
        chs, en = pair
        matches = None
        if chs and not en:
            matches = real_bi_chs.get(chs) or fb_bi_chs.get(chs)
        elif en and not chs:
            matches = real_bi_en.get(en) or fb_bi_en.get(en)
        fallback_canonical[pair] = matches[0] if matches and len(matches) == 1 else pair
    return real_canonical, fallback_canonical


def resolve_metadata_fallback_speakers(
    speakers: Sequence[dm.SpeakerRecord],
    metadata_speakers_by_collection: Mapping[str, AbstractSet[tuple[str, str]]],
) -> tuple[list[dm.SpeakerRecord], dict[str, tuple[int, ...]], dict[int, tuple[str, str]]]:
    out_speakers = list(speakers)
    pair_to_id: dict[tuple[str, str], int] = {
        (record.name_chs, record.name_en): record.speaker_id for record in out_speakers
    }
    id_to_pair: dict[int, tuple[str, str]] = {
        record.speaker_id: (record.name_chs, record.name_en) for record in out_speakers
    }
    if not metadata_speakers_by_collection:
        return out_speakers, {}, id_to_pair

    observed_fallback = {
        pair
        for pairs in metadata_speakers_by_collection.values()
        for pair in pairs
        if pair[0] or pair[1]
    }
    _, canonical_of = canonicalize_speaker_pairs(set(pair_to_id), observed_fallback)

    new_pairs = sorted(pair for pair in set(canonical_of.values()) if pair not in pair_to_id)
    next_id = max(id_to_pair, default=0) + 1
    for pair in new_pairs:
        pair_to_id[pair] = next_id
        id_to_pair[next_id] = pair
        out_speakers.append(
            dm.SpeakerRecord(
                speaker_id=next_id,
                name_chs=pair[0],
                name_en=pair[1],
            )
        )
        next_id += 1

    fallback_ids_by_collection: dict[str, tuple[int, ...]] = {}
    for collection_id, pairs in metadata_speakers_by_collection.items():
        ids = sorted({pair_to_id[canonical_of[pair]] for pair in pairs if pair in canonical_of})
        if ids:
            fallback_ids_by_collection[collection_id] = tuple(ids)
    return out_speakers, fallback_ids_by_collection, id_to_pair


def build_collection_speaker_counts(
    lines: Iterable[dm.DialogueLineRecord],
    *,
    voiced_line_ids: AbstractSet[int] | None = None,
    fallback_speaker_ids_by_collection: Mapping[str, Sequence[int]] | None = None,
) -> list[dm.CollectionSpeakerCountRecord]:
    primary_counts, voiced_counts, override_counts, title_counts = _accumulate_counts(
        lines, voiced_line_ids=voiced_line_ids
    )
    records = [
        dm.CollectionSpeakerCountRecord(
            collection_id=collection_id,
            speaker_id=speaker_id,
            line_count=count,
            voiced_line_count=voiced_counts[collection_id].get(speaker_id, 0),
            override_variants=_to_variants(override_counts.get((collection_id, speaker_id))),
            title_variants=_to_variants(title_counts.get((collection_id, speaker_id))),
        )
        for collection_id, counts in primary_counts.items()
        for speaker_id, count in counts.items()
    ]
    if fallback_speaker_ids_by_collection:
        existing = {(record.collection_id, record.speaker_id) for record in records}
        for collection_id, speaker_ids in fallback_speaker_ids_by_collection.items():
            for speaker_id in speaker_ids:
                if (collection_id, speaker_id) not in existing:
                    existing.add((collection_id, speaker_id))
                    records.append(
                        dm.CollectionSpeakerCountRecord(
                            collection_id=collection_id,
                            speaker_id=speaker_id,
                            line_count=0,
                            voiced_line_count=0,
                            is_metadata_fallback=True,
                        )
                    )
    records.sort(
        key=lambda record: (
            record.collection_id,
            record.is_metadata_fallback,
            -record.line_count,
            record.speaker_id,
        )
    )
    return records


def build_changelog_speaker_counts(
    changed_lines: Iterable[tuple[dm.DialogueLineRecord, dm.DialogueChangelogLineRecord]],
    *,
    voiced_line_ids: AbstractSet[int] | None = None,
    fallback_speaker_ids_by_collection: Mapping[str, Sequence[int]] | None = None,
) -> list[dm.DialogueChangelogSpeakerRecord]:
    keys: set[tuple[str, int]] = set()
    new_chs: Counter[tuple[str, int]] = Counter()
    new_en: Counter[tuple[str, int]] = Counter()
    new_voiced_chs: Counter[tuple[str, int]] = Counter()
    new_voiced_en: Counter[tuple[str, int]] = Counter()
    mod_chs: Counter[tuple[str, int]] = Counter()
    mod_en: Counter[tuple[str, int]] = Counter()
    override_counts: dict[tuple[str, int], Counter[int]] = defaultdict(Counter)
    title_counts: dict[tuple[str, int], Counter[int]] = defaultdict(Counter)

    for line, cl_entry in changed_lines:
        if (speaker_id := line.speaker_id) is None:
            continue
        bucket = (line.collection_id, speaker_id)
        keys.add(bucket)
        is_voiced = voiced_line_ids is not None and line.line_id in voiced_line_ids
        is_added = False
        if cl_entry.change_kind_chs == "added":
            new_chs[bucket] += 1
            if is_voiced:
                new_voiced_chs[bucket] += 1
            is_added = True
        elif cl_entry.change_kind_chs == "modified":
            mod_chs[bucket] += 1
        if cl_entry.change_kind_en == "added":
            new_en[bucket] += 1
            if is_voiced:
                new_voiced_en[bucket] += 1
            is_added = True
        elif cl_entry.change_kind_en == "modified":
            mod_en[bucket] += 1
        if is_added:
            if line.override_speaker_id is not None:
                override_counts[bucket][line.override_speaker_id] += 1
            if line.title_speaker_id is not None:
                title_counts[bucket][line.title_speaker_id] += 1

    records = [
        dm.DialogueChangelogSpeakerRecord(
            collection_id=collection_id,
            speaker_id=speaker_id,
            new_line_count_chs=new_chs[(collection_id, speaker_id)],
            new_line_count_en=new_en[(collection_id, speaker_id)],
            new_voiced_line_count_chs=new_voiced_chs[(collection_id, speaker_id)],
            new_voiced_line_count_en=new_voiced_en[(collection_id, speaker_id)],
            modified_line_count_chs=mod_chs[(collection_id, speaker_id)],
            modified_line_count_en=mod_en[(collection_id, speaker_id)],
            override_variants=_to_variants(override_counts.get((collection_id, speaker_id))),
            title_variants=_to_variants(title_counts.get((collection_id, speaker_id))),
        )
        for collection_id, speaker_id in keys
    ]
    if fallback_speaker_ids_by_collection:
        existing = {(record.collection_id, record.speaker_id) for record in records}
        for collection_id, speaker_ids in fallback_speaker_ids_by_collection.items():
            for speaker_id in speaker_ids:
                if (collection_id, speaker_id) not in existing:
                    existing.add((collection_id, speaker_id))
                    records.append(
                        dm.DialogueChangelogSpeakerRecord(
                            collection_id=collection_id,
                            speaker_id=speaker_id,
                            is_metadata_fallback=True,
                        )
                    )
    records.sort(key=lambda record: (record.collection_id, record.speaker_id))
    return records
