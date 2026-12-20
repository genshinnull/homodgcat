from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from homodgcat.core.version import parse_version
from homodgcat.dialogue.extractors import DialogueBlobCache
from homodgcat.dialogue.voice import (
    VOICE_GENDER_ANY,
    VOICE_GENDER_FEMALE,
    VOICE_GENDER_MALE,
    VOICE_LUT_PATH,
    VOICE_NS_DIALOG,
    VOICE_NS_REMINDER,
    VoiceIndex,
    VoiceRef,
    VoiceRefRow,
    extract_voice_index,
    extract_voice_lut,
    merge_voice_indexes,
    overlay_beta_voices,
    parse_voice_cue_token,
)
from homodgcat.schemas import models as schema_models
from homodgcat.schemas import resolver as schema_resolver
from homodgcat.schemas import validator as schema_validator
from homodgcat.sources.base import DIALOGUE_TREE_PATHS
from homodgcat.sources.git_reader import GitSnapshotReader
from homodgcat.sources.timeline import Snapshot

from . import _fixtures as fx

_LOW_CFG = schema_models.ResolverConfig(
    min_readable_rows=1, min_doc_join_matches=1, min_textmap_matches=1, min_talk_title_hits=1
)
_VG = schema_models.BINOUTPUT_VOICE_ITEMS_GROUP


def _j(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _snap(files: Mapping[str, object], version: str = "7.3") -> Snapshot:
    ver, rdr = parse_version(version), fx.MemoryReader(files)
    return Snapshot(ver, 0, rdr, rdr, False, ver)


class TestVoiceSchemas:
    def test_camel_case_and_obfuscated_beta_voice_schema_resolution(self) -> None:
        base = fx.build_snapshot_files("7.2", include_dialogue=True)
        rel_files = dict(base)
        rel_files["BinOutput/Voice/Items/1001.json"] = _j(
            {
                "guid-1": {
                    "guid": "guid-1",
                    "playRate": 1.0,
                    "personalConfig": 2,
                    "gameTrigger": "Dialog",
                    "gameTriggerArgs": 50001,
                    "sourceNames": [
                        {
                            "sourceFileName": r"VO_AQ\VO_hero\vo_ZDAQ7028_3_hero_02.wem",
                            "rate": 1.0,
                            "avatarName": "Switch_hero",
                            "gender": 2,
                            "emotion": "",
                        },
                        {
                            "sourceFileName": r"VO_AQ\VO_heroine\vo_ZDAQ7028_3_heroine_02.wem",
                            "rate": 1.0,
                            "avatarName": "Switch_heroine",
                            "gender": 1,
                            "emotion": "",
                        },
                    ],
                },
                "guid-2": {
                    "guid": "guid-2",
                    "playRate": 1.0,
                    "personalConfig": 2,
                    "gameTrigger": "DungeonReminder",
                    "gameTriggerArgs": 9001,
                    "sourceNames": [
                        {
                            "sourceFileName": r"VO_AQ\VO_paimon\vo_rem_01.wem",
                            "rate": 1.0,
                            "avatarName": "",
                            "emotion": "",
                        }
                    ],
                },
                "guid-stub": {
                    "guid": "guid-stub",
                    "playRate": 1.0,
                    "personalConfig": 2,
                    "gameTrigger": "Dialog",
                },
            }
        )
        rel_snap = _snap(rel_files, "7.3")
        rel_map, rel_report = schema_resolver.resolve_snapshot_schema(rel_snap, config=_LOW_CFG)
        assert _VG in rel_map.sources
        assert rel_map.get_fields(_VG) == {
            "gameTrigger": "gameTrigger",
            "gameTriggerArgs": "gameTriggerArgs",
            "sourceNames": "sourceNames",
            "sourceNames.sourceFileName": "sourceFileName",
            "sourceNames.avatarName": "avatarName",
            "sourceNames.gender": "gender",
        }
        rel_tiers = {d.canonical_field: d.tier for d in rel_report.diagnostics if d.source == _VG}
        assert all(tier == "tier1" for tier in rel_tiers.values())
        assert schema_validator.validate_snapshot_schema(rel_snap, rel_map, config=_LOW_CFG).ok

        beta_files = dict(base)
        beta_files["BinOutput/Voice/Items/211557419.json"] = _j(
            {
                "e8e7e1ce": {
                    "FPOEJNLBBEF": 2,
                    "GNAIJKDEPCB": 1,
                    "JOBCDHOENHE": "Dialog",
                    "PLMEIPELKPI": 50001,
                    "GFFHOAHOJFH": [
                        {
                            "GMMMFLBFKHE": 1,
                            "MICCIIMKMOL": "Switch_hero",
                            "NEJFDOJBODD": r"VO_AQ\VO_hero\vo_ZDAQ7028_3_hero_02.wem",
                            "OAEDPBHGHKD": 2,
                        },
                        {
                            "GMMMFLBFKHE": 1,
                            "MICCIIMKMOL": "Switch_heroine",
                            "NEJFDOJBODD": r"VO_AQ\VO_heroine\vo_ZDAQ7028_3_heroine_02.wem",
                            "OAEDPBHGHKD": 1,
                        },
                    ],
                },
                "a325ab5b": {
                    "FPOEJNLBBEF": 2,
                    "GNAIJKDEPCB": 1,
                    "JOBCDHOENHE": "DungeonReminder",
                    "PLMEIPELKPI": 9001,
                    "GFFHOAHOJFH": [
                        {
                            "GMMMFLBFKHE": 1,
                            "NEJFDOJBODD": r"VO_AQ\VO_paimon\vo_ZDAQ7034_1_paimon_01.wem",
                        }
                    ],
                },
            }
        )
        beta_snap = _snap(beta_files, "7.3.50")
        beta_map, beta_report = schema_resolver.resolve_snapshot_schema(beta_snap, config=_LOW_CFG)
        assert beta_map.get_fields(_VG) == {
            "gameTrigger": "JOBCDHOENHE",
            "gameTriggerArgs": "PLMEIPELKPI",
            "sourceNames": "GFFHOAHOJFH",
            "sourceNames.sourceFileName": "NEJFDOJBODD",
            "sourceNames.avatarName": "MICCIIMKMOL",
            "sourceNames.gender": "OAEDPBHGHKD",
        }
        beta_tiers = {d.canonical_field: d.tier for d in beta_report.diagnostics if d.source == _VG}
        assert all(tier == "tier1" for tier in beta_tiers.values())
        assert schema_validator.validate_snapshot_schema(beta_snap, beta_map, config=_LOW_CFG).ok

    def test_optional_voice_source_and_optional_subfields_graceful_noop(self) -> None:
        base = fx.build_snapshot_files("7.2", include_dialogue=True)
        no_voice_snap = _snap(base, "7.2.54")
        no_voice_map, _ = schema_resolver.resolve_snapshot_schema(no_voice_snap, config=_LOW_CFG)
        assert _VG not in no_voice_map.sources
        assert schema_validator.validate_snapshot_schema(
            no_voice_snap, no_voice_map, config=_LOW_CFG
        ).ok
        assert extract_voice_index(no_voice_snap.open_dialogue_reader(), no_voice_map) == {}

        minimal_voice = dict(base)
        minimal_voice["BinOutput/Voice/Items/3001.json"] = _j(
            {
                "g1": {
                    "JOBCDHOENHE": "Dialog",
                    "PLMEIPELKPI": 50001,
                    "FPOEJNLBBEF": 2,
                    "GFFHOAHOJFH": [
                        {
                            "GMMMFLBFKHE": 1,
                            "NEJFDOJBODD": r"VO_AQ\VO_paimon\vo_test_01.wem",
                        }
                    ],
                }
            }
        )
        min_snap = _snap(minimal_voice, "7.3.50")
        min_map, _ = schema_resolver.resolve_snapshot_schema(min_snap, config=_LOW_CFG)
        assert set(min_map.get_fields(_VG)) == {
            "gameTrigger",
            "gameTriggerArgs",
            "sourceNames",
            "sourceNames.sourceFileName",
        }
        assert schema_validator.validate_snapshot_schema(min_snap, min_map, config=_LOW_CFG).ok


class TestVoiceExtractor:
    def test_multi_schema_fallback_hygiene_and_namespace_isolation(self) -> None:
        files: dict[str, str] = {
            "BinOutput/Voice/Items/1001.json": _j(
                {
                    "camel-hero": {
                        "gameTrigger": "Dialog",
                        "gameTriggerArgs": 70280434,
                        "personalConfig": 2,
                        "sourceNames": [
                            {
                                "sourceFileName": r"VO_AQ\VO_hero\vo_ZDAQ7028_3_hero_02.wem",
                                "rate": 1.0,
                                "avatarName": "Switch_hero",
                                "gender": 2,
                            },
                            {
                                "sourceFileName": r"VO_AQ\VO_hero\vo_ZDAQ7028_3_hero_02.wem",
                                "rate": 1.0,
                                "avatarName": "Switch_hero",
                                "gender": 2,
                            },
                            {
                                "sourceFileName": r"VO_AQ\VO_heroine\vo_ZDAQ7028_3_heroine_02.wem",
                                "rate": 1.0,
                                "avatarName": "Switch_heroine",
                                "gender": 1,
                            },
                        ],
                    },
                    "same-id-reminder": {
                        "gameTrigger": "DungeonReminder",
                        "gameTriggerArgs": 70280434,
                        "personalConfig": 2,
                        "sourceNames": [
                            {
                                "sourceFileName": r"VO_AQ\VO_paimon\vo_rem_70280434_01.wem",
                                "rate": 1.0,
                            }
                        ],
                    },
                    "ignored-card": {
                        "gameTrigger": "Card",
                        "gameTriggerArgs": 888801,
                        "sourceNames": [{"sourceFileName": r"VO_Card\VO_test\vo_card_01.wem"}],
                    },
                    "ignored-fetter": {
                        "gameTrigger": "Fetter",
                        "gameTriggerArgs": 888802,
                        "sourceNames": [{"sourceFileName": r"VO_Fetter\VO_test\vo_fetter_01.wem"}],
                    },
                    "empty-stub-list": {
                        "gameTrigger": "Dialog",
                        "gameTriggerArgs": 888803,
                        "sourceNames": [],
                    },
                    "empty-stub-missing": {
                        "gameTrigger": "Dialog",
                        "gameTriggerArgs": 888804,
                    },
                    "non-wem-stub": {
                        "gameTrigger": "Dialog",
                        "gameTriggerArgs": 888805,
                        "sourceNames": [{"sourceFileName": "not_a_voice_file.txt"}],
                    },
                }
            ),
            "BinOutput/Voice/Items/1002.json": _j(
                {
                    "legacy-obf-plain": {
                        "BHOKINENJBN": "Dialog",
                        "CJPHHLMAGCH": 2,
                        "OICDLNMHIEH": 1,
                        "MEDGFBMLDDK": 722791803,
                        "JKDJFGBGOEB": [
                            {
                                "AODKLFKNGNC": 0,
                                "DCIHFJLBLAP": r"VO_WQ\VO_NPC\vo_RCJWQ002_17_takeuchi_03.wem",
                                "GDIJGLOHHFM": "",
                                "MNEIAGGGAGO": 1,
                                "PNCPHAILKCK": "",
                            }
                        ],
                    },
                    "legacy-obf-gendered": {
                        "BHOKINENJBN": "Dialog",
                        "CJPHHLMAGCH": 2,
                        "OICDLNMHIEH": 1,
                        "MEDGFBMLDDK": 722791804,
                        "JKDJFGBGOEB": [
                            {
                                "AODKLFKNGNC": 2,
                                "DCIHFJLBLAP": r"VO_EQ\VO_hero\vo_EQHDJ503_11_hero_01.wem",
                                "GDIJGLOHHFM": "Switch_hero",
                                "MNEIAGGGAGO": 1,
                            },
                            {
                                "AODKLFKNGNC": 1,
                                "DCIHFJLBLAP": r"VO_EQ\VO_heroine\vo_EQHDJ503_11_heroine_01.wem",
                                "GDIJGLOHHFM": "Switch_heroine",
                                "MNEIAGGGAGO": 1,
                            },
                        ],
                    },
                }
            ),
            "BinOutput/Voice/Items/1003.json": _j(
                {
                    "pascal-legacy": {
                        "GameTrigger": "Dialog",
                        "gameTriggerArgs": 690571101,
                        "personalConfig": 2,
                        "SourceNames": [
                            {
                                "sourceFileName": (
                                    r"VO_friendship\VO_itto\vo_itto_spice_pref_01.wem"
                                ),
                                "rate": 1.0,
                            }
                        ],
                    }
                }
            ),
            "BinOutput/Voice/Items/1004.json": _j(
                {
                    "beta-obf": {
                        "JOBCDHOENHE": "Dialog",
                        "PLMEIPELKPI": 698540230,
                        "FPOEJNLBBEF": 2,
                        "GNAIJKDEPCB": 1,
                        "GFFHOAHOJFH": [
                            {
                                "GMMMFLBFKHE": 1,
                                "NEJFDOJBODD": (
                                    r"VO_Anecdote\VO_NPC\vo_anecdote_110501_nervousthin_01.wem"
                                ),
                            }
                        ],
                    }
                }
            ),
        }
        camel_mapping = schema_models.FieldMapping(
            version="7.3",
            sources={
                _VG: schema_models.SourceFieldMapping(
                    fields={
                        "gameTrigger": "gameTrigger",
                        "gameTriggerArgs": "gameTriggerArgs",
                        "sourceNames": "sourceNames",
                        "sourceNames.sourceFileName": "sourceFileName",
                        "sourceNames.gender": "gender",
                        "sourceNames.avatarName": "avatarName",
                    }
                )
            },
        )
        reader = fx.MemoryReader(files)
        with_map = extract_voice_index(reader, camel_mapping)
        without_map = extract_voice_index(reader)
        assert with_map == without_map

        expected: VoiceIndex = {
            (VOICE_NS_DIALOG, 70280434): (
                VoiceRef(r"VO_AQ\VO_hero\vo_ZDAQ7028_3_hero_02.wem", VOICE_GENDER_MALE),
                VoiceRef(r"VO_AQ\VO_heroine\vo_ZDAQ7028_3_heroine_02.wem", VOICE_GENDER_FEMALE),
            ),
            (VOICE_NS_REMINDER, 70280434): (
                VoiceRef(r"VO_AQ\VO_paimon\vo_rem_70280434_01.wem", VOICE_GENDER_ANY),
            ),
            (VOICE_NS_DIALOG, 722791803): (
                VoiceRef(r"VO_WQ\VO_NPC\vo_RCJWQ002_17_takeuchi_03.wem", VOICE_GENDER_ANY),
            ),
            (VOICE_NS_DIALOG, 722791804): (
                VoiceRef(r"VO_EQ\VO_hero\vo_EQHDJ503_11_hero_01.wem", VOICE_GENDER_MALE),
                VoiceRef(r"VO_EQ\VO_heroine\vo_EQHDJ503_11_heroine_01.wem", VOICE_GENDER_FEMALE),
            ),
            (VOICE_NS_DIALOG, 690571101): (
                VoiceRef(r"VO_friendship\VO_itto\vo_itto_spice_pref_01.wem", VOICE_GENDER_ANY),
            ),
            (VOICE_NS_DIALOG, 698540230): (
                VoiceRef(
                    r"VO_Anecdote\VO_NPC\vo_anecdote_110501_nervousthin_01.wem",
                    VOICE_GENDER_ANY,
                ),
            ),
        }
        assert with_map == expected

    def test_cross_file_tiebreak_with_camel_lut_obfuscated_lut_and_sorted_fallback(self) -> None:
        base_items: dict[str, str] = {
            "BinOutput/Voice/Items/100001.json": _j(
                {
                    "a1": {
                        "gameTrigger": "Dialog",
                        "gameTriggerArgs": 500001,
                        "sourceNames": [{"sourceFileName": r"VO_AQ\VO_paimon\vo_from_100001.wem"}],
                    },
                    "a2": {
                        "gameTrigger": "Dialog",
                        "gameTriggerArgs": 500002,
                        "sourceNames": [{"sourceFileName": r"VO_AQ\VO_paimon\vo_500002_first.wem"}],
                    },
                }
            ),
            "BinOutput/Voice/Items/200002.json": _j(
                {
                    "b1": {
                        "gameTrigger": "Dialog",
                        "gameTriggerArgs": 500001,
                        "sourceNames": [{"sourceFileName": r"VO_AQ\VO_paimon\vo_from_200002.wem"}],
                    },
                    "b2": {
                        "gameTrigger": "Dialog",
                        "gameTriggerArgs": 500002,
                        "sourceNames": [
                            {"sourceFileName": r"VO_AQ\VO_paimon\vo_500002_second.wem"}
                        ],
                    },
                }
            ),
        }

        no_lut_voices = extract_voice_index(fx.MemoryReader(base_items))
        assert no_lut_voices[(VOICE_NS_DIALOG, 500001)] == (
            VoiceRef(r"VO_AQ\VO_paimon\vo_from_100001.wem", VOICE_GENDER_ANY),
        )
        assert no_lut_voices[(VOICE_NS_DIALOG, 500002)] == (
            VoiceRef(r"VO_AQ\VO_paimon\vo_500002_first.wem", VOICE_GENDER_ANY),
        )

        camel_lut_files = {
            **base_items,
            VOICE_LUT_PATH: _j(
                {
                    "15095": {
                        "fileID": 200002,
                        "gameTrigger": "Dialog",
                        "gameTriggerArgs": 500001,
                    }
                }
            ),
        }
        camel_reader = fx.MemoryReader(camel_lut_files)
        assert extract_voice_lut(camel_reader, frozenset({"100001", "200002"})) == {
            (VOICE_NS_DIALOG, 500001): "200002"
        }
        camel_lut_voices = extract_voice_index(camel_reader)
        assert camel_lut_voices[(VOICE_NS_DIALOG, 500001)] == (
            VoiceRef(r"VO_AQ\VO_paimon\vo_from_200002.wem", VOICE_GENDER_ANY),
        )
        assert camel_lut_voices[(VOICE_NS_DIALOG, 500002)] == (
            VoiceRef(r"VO_AQ\VO_paimon\vo_500002_first.wem", VOICE_GENDER_ANY),
        )

        obf_files = {
            "BinOutput/Voice/Items/300001.json": _j(
                {
                    "x1": {
                        "JOBCDHOENHE": "DungeonReminder",
                        "PLMEIPELKPI": 900001,
                        "GFFHOAHOJFH": [
                            {"GMMMFLBFKHE": 1, "NEJFDOJBODD": r"VO_AQ\VO_paimon\vo_old.wem"}
                        ],
                    }
                }
            ),
            "BinOutput/Voice/Items/400002.json": _j(
                {
                    "x2": {
                        "JOBCDHOENHE": "DungeonReminder",
                        "PLMEIPELKPI": 900001,
                        "GFFHOAHOJFH": [
                            {"GMMMFLBFKHE": 1, "NEJFDOJBODD": r"VO_AQ\VO_paimon\vo_lut_win.wem"}
                        ],
                    }
                }
            ),
            VOICE_LUT_PATH: _j(
                {
                    "999999": {
                        "JOBCDHOENHE": "DungeonReminder",
                        "LPIPJKAGBKI": 400002,
                        "PLMEIPELKPI": 900001,
                    }
                }
            ),
        }
        obf_voices = extract_voice_index(fx.MemoryReader(obf_files))
        assert obf_voices[(VOICE_NS_REMINDER, 900001)] == (
            VoiceRef(r"VO_AQ\VO_paimon\vo_lut_win.wem", VOICE_GENDER_ANY),
        )

    def test_git_reader_with_dialogue_tree_paths_and_blob_cache(self, tmp_path: Path) -> None:
        repo = tmp_path / "voice_repo"
        files = {
            "BinOutput/Voice/Items/555.json": _j(
                {
                    "g1": {
                        "gameTrigger": "Dialog",
                        "gameTriggerArgs": 123456,
                        "sourceNames": [{"sourceFileName": r"VO_EQ\VO_pingmo\vo_eq_01.wem"}],
                    }
                }
            ),
            VOICE_LUT_PATH: _j(
                {"1": {"fileID": 555, "gameTrigger": "Dialog", "gameTriggerArgs": 123456}}
            ),
        }
        shas = fx.make_git_repo(repo, [("v1", files)])
        cache = DialogueBlobCache()
        with GitSnapshotReader(repo, shas[0], tree_paths=DIALOGUE_TREE_PATHS) as reader:
            first = extract_voice_index(reader, blob_cache=cache)
            second = extract_voice_index(reader, blob_cache=cache)
        expected = {
            (VOICE_NS_DIALOG, 123456): (
                VoiceRef(r"VO_EQ\VO_pingmo\vo_eq_01.wem", VOICE_GENDER_ANY),
            )
        }
        assert first == expected
        assert second == expected

    def test_overlay_beta_voices_preserves_retired_rel_and_tracks_updates(self) -> None:
        rel_voices: VoiceIndex = {
            (VOICE_NS_DIALOG, 100): (VoiceRef(r"VO_EQ\VO_paimon\vo_retired_01.wem", 0),),
            (VOICE_NS_DIALOG, 200): (VoiceRef(r"VO_AQ\VO_paimon\vo_shared_01.wem", 0),),
            (VOICE_NS_DIALOG, 300): (VoiceRef(r"VO_WQ\VO_flins\vo_20.wem", 0),),
            (VOICE_NS_REMINDER, 400): (VoiceRef(r"VO_AQ\VO_paimon\vo_old_rem.wem", 0),),
        }
        beta_voices: VoiceIndex = {
            (VOICE_NS_DIALOG, 200): (VoiceRef(r"VO_AQ\VO_paimon\vo_shared_01.wem", 0),),
            (VOICE_NS_DIALOG, 300): (
                VoiceRef(r"VO_WQ\VO_flins\vo_20.wem", 0),
                VoiceRef(r"VO_WQ\VO_flins\vo_42.wem", 0),
            ),
            (VOICE_NS_REMINDER, 400): (VoiceRef(r"VO_AQ\VO_paimon\vo_new_rem.wem", 0),),
            (VOICE_NS_DIALOG, 500): (
                VoiceRef(r"VO_Anecdote\VO_NPC\vo_anecdote_110501_nervousthin_01.wem", 0),
            ),
        }

        rel_only_rows = overlay_beta_voices(rel_voices)
        assert all(row.in_rel and not row.in_beta for row in rel_only_rows)
        assert len(rel_only_rows) == 4

        empty_beta_rows = overlay_beta_voices(rel_voices, {})
        assert all(row.in_rel and row.in_beta for row in empty_beta_rows)
        assert len(empty_beta_rows) == 4

        merged_idx = merge_voice_indexes(rel_voices, beta_voices)
        assert set(merged_idx) == {
            (VOICE_NS_DIALOG, 100),
            (VOICE_NS_DIALOG, 200),
            (VOICE_NS_DIALOG, 300),
            (VOICE_NS_DIALOG, 500),
            (VOICE_NS_REMINDER, 400),
        }
        assert merged_idx[(VOICE_NS_REMINDER, 400)] == (
            VoiceRef(r"VO_AQ\VO_paimon\vo_new_rem.wem", 0),
        )

        rows = overlay_beta_voices(rel_voices, beta_voices)
        assert rows == [
            VoiceRefRow(
                source_ns=VOICE_NS_DIALOG,
                dialog_node_id=100,
                take_idx=0,
                source_file=r"VO_EQ\VO_paimon\vo_retired_01.wem",
                gender=0,
                in_rel=True,
                in_beta=True,
            ),
            VoiceRefRow(
                source_ns=VOICE_NS_DIALOG,
                dialog_node_id=200,
                take_idx=0,
                source_file=r"VO_AQ\VO_paimon\vo_shared_01.wem",
                gender=0,
                in_rel=True,
                in_beta=True,
            ),
            VoiceRefRow(
                source_ns=VOICE_NS_DIALOG,
                dialog_node_id=300,
                take_idx=0,
                source_file=r"VO_WQ\VO_flins\vo_20.wem",
                gender=0,
                in_rel=True,
                in_beta=True,
            ),
            VoiceRefRow(
                source_ns=VOICE_NS_DIALOG,
                dialog_node_id=300,
                take_idx=1,
                source_file=r"VO_WQ\VO_flins\vo_42.wem",
                gender=0,
                in_rel=False,
                in_beta=True,
            ),
            VoiceRefRow(
                source_ns=VOICE_NS_DIALOG,
                dialog_node_id=500,
                take_idx=0,
                source_file=r"VO_Anecdote\VO_NPC\vo_anecdote_110501_nervousthin_01.wem",
                gender=0,
                in_rel=False,
                in_beta=True,
            ),
            VoiceRefRow(
                source_ns=VOICE_NS_REMINDER,
                dialog_node_id=400,
                take_idx=0,
                source_file=r"VO_AQ\VO_paimon\vo_new_rem.wem",
                gender=0,
                in_rel=False,
                in_beta=True,
            ),
            VoiceRefRow(
                source_ns=VOICE_NS_REMINDER,
                dialog_node_id=400,
                take_idx=1,
                source_file=r"VO_AQ\VO_paimon\vo_old_rem.wem",
                gender=0,
                in_rel=True,
                in_beta=False,
            ),
        ]

    @pytest.mark.parametrize(
        ("source_file", "expected"),
        [
            (
                r"VO_Anecdote\VO_NPC\vo_anecdote_110501_nervousthin_01.wem",
                ("VO_NPC", "nervousthin"),
            ),
            (
                r"VO_EQ\VO_NPC\vo_SCHJEQ002_2_kichiboushi_04c_1.wem",
                ("VO_NPC", "kichiboushi"),
            ),
            (
                r"VO_inGame\VO_NPC\NPC_XM\vo_npc_xm_f_fargana_01.wem",
                ("VO_NPC", "fargana"),
            ),
            (
                r"VO_AQ\VO_hero\vo_ZDAQ7028_3_hero_02.wem",
                ("VO_hero", "hero"),
            ),
            (
                r"VO_AQ\VO_heroine\vo_ZDAQ7028_3_heroine_02.wem",
                ("VO_heroine", "heroine"),
            ),
            (
                r"VO_EQ\VO_pingmo\vo_EQ_01_pingmo_01.wem",
                ("VO_pingmo", "pingmo"),
            ),
            (
                r"VO_HS\VO_pingmo\vo_pingmo_mimitomo_friendship1_01.wem",
                ("VO_pingmo", "pingmo"),
            ),
            (
                r"VO_tips\vo_tips_hexenzirkel\VO_nicole\vo_tips_hexenzirkel_NK_001_1_nicole_20.wem",
                ("VO_nicole", "nicole"),
            ),
            (
                r"VO_Tower\vo_mualani_saferoom_others_03.wem",
                ("VO_Tower", "mualani"),
            ),
            (
                r"VO_spice\vo_noelle_spice_event_pref_01.wem",
                ("VO_spice", "noelle"),
            ),
            (
                r"VO_AQ\GNR01_REMIXED_M.wem",
                ("VO_AQ", "GNR01_REMIXED_M"),
            ),
            (
                r"VO_LQ\VO_CS\vo_RZLQ004_CS_hero_modal_04.wem",
                ("VO_CS", "hero"),
            ),
            (
                "VO_AQ/VO_paimon/vo_test_01.wem",
                ("VO_paimon", "paimon"),
            ),
            (
                "vo_lone_speaker_02a.wem",
                ("", "speaker"),
            ),
            (
                "",
                ("", ""),
            ),
        ],
    )
    def test_parse_voice_cue_token(self, source_file: str, expected: tuple[str, str]) -> None:
        assert parse_voice_cue_token(source_file) == expected
