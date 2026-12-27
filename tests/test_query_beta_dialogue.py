from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from homodgcat.cli.main import main as cli_main
from homodgcat.core.types import Channel
from homodgcat.query import (
    AddedChange,
    BundleSearcher,
    DocKeysRequest,
    ExactQuery,
    ExactTerm,
    FuzzyQuery,
    ModifiedChange,
    QuestCollectionContent,
    SearchRequest,
)
from tests._fixtures import V73
from tests._sql_fixtures import SqliteBundleBuilder, build_beta_dialogue_bundle


def test_tantivy_and_text_channel_isolation_on_shared_doc_ids(tmp_path: Path) -> None:
    bdir, _ = build_beta_dialogue_bundle(tmp_path / "dual_bundle", variant="query")
    with BundleSearcher(bdir, manifest_sha256=None) as s:
        txt = s.text
        bs = txt.search(SearchRequest(channel="BETA", locale="EN", speaker_name="BetaHero"))
        assert [h.doc_id for h in bs.hits] == [6, 8, 2]
        sh = next(h for h in bs.hits if h.doc_id == 2)
        assert len(sh.keys) == 1
        ref = sh.keys[0].dialogue_refs[0]
        assert [r.collection_id for r in sh.keys[0].dialogue_refs] == ["quest:200"]
        assert (ref.speaker_name, ref.activity_id, ref.activity_title) == (
            "BetaHero",
            600,
            "Beta Event",
        )
        zero_reqs = (
            SearchRequest(channel="REL", locale="EN", speaker_name="BetaHero"),
            SearchRequest(channel="REL", locale="EN", talk_role_id="2002"),
            SearchRequest(channel="REL", locale="EN", collection_id="quest:200"),
            SearchRequest(channel="REL", locale="EN", chapter_id=20),
            SearchRequest(channel="REL", locale="EN", activity_id=600),
            SearchRequest(channel="BETA", locale="EN", talk_role_id="1001"),
            SearchRequest(channel="BETA", locale="EN", collection_id="quest:100"),
            SearchRequest(channel="BETA", locale="EN", chapter_id=10),
            SearchRequest(channel="BETA", locale="EN", activity_id=500),
            SearchRequest(channel="BETA", locale="EN", speaker_name="RelSpeaker"),
            SearchRequest(channel="BETA", locale="EN", speaker_name="MetaGhost"),
            SearchRequest(channel="REL", locale="EN", text_sources=["Subtitle"], chapter_id=20),
        )
        assert all(txt.search(r).total == 0 for r in zero_reqs)
        for req in (
            SearchRequest(channel="BETA", locale="EN", talk_role_id="2002"),
            SearchRequest(channel="BETA", locale="EN", collection_id="quest:200"),
            SearchRequest(channel="BETA", locale="EN", chapter_id=20),
            SearchRequest(channel="BETA", locale="EN", activity_id=600),
        ):
            assert 2 in [h.doc_id for h in txt.search(req).hits]
        bsub = txt.search(
            SearchRequest(channel="BETA", locale="EN", text_sources=["Subtitle"], chapter_id=20)
        )
        sref = bsub.hits[0].keys[0].dialogue_refs[0]
        assert ([h.doc_id for h in bsub.hits], sref.collection_id, sref.source_kind) == (
            [10],
            "quest:200",
            "subtitle",
        )
        dk = txt.doc_keys(DocKeysRequest(doc_id=2, channel="BETA", collection_id="quest:200"))
        assert (dk.total, dk.keys[0].dialogue_refs[0].collection_id) == (1, "quest:200")
        assert (
            txt.doc_keys(DocKeysRequest(doc_id=2, channel="REL", collection_id="quest:200")).total
            == 0
        )
        for ch, exp in (("BETA", "quest:200"), ("REL", "quest:100")):
            lk = txt.lookup_key("k_shared", locale="EN", channel=ch)
            assert (lk.total, lk.hits[0].keys[0].dialogue_refs[0].collection_id) == (1, exp)
        eq = ExactQuery(expr=ExactTerm(text="New beta"))
        ex = txt.search(
            SearchRequest(channel="BETA", locale="EN", query=eq, ref_kinds=["dialogue"])
        )
        assert [h.doc_id for h in ex.hits] == [6]
        cm = txt.search(
            SearchRequest(
                channel="BETA",
                locale="EN",
                changelog="modified",
                speaker_name="BetaHero",
                collection_id="quest:200",
            )
        )
        assert [h.doc_id for h in cm.hits] == [6] and isinstance(cm.hits[0].change, ModifiedChange)
        ca = txt.search(
            SearchRequest(channel="BETA", locale="EN", changelog="all", speaker_name="BetaHero")
        )
        assert {h.doc_id for h in ca.hits} == {6, 8}


def test_autocomplete_channel_scoping_and_metadata_speaker_exclusion(tmp_path: Path) -> None:
    bdir, _ = build_beta_dialogue_bundle(tmp_path / "ac_bundle", variant="query")
    with BundleSearcher(bdir, manifest_sha256=None) as s:
        dlg = s.dialogue
        bs = dlg.autocomplete_speakers("Beta", channel="BETA", locale="EN")
        assert [(x.name, x.line_count, x.talk_role_ids) for x in bs] == [("BetaHero", 3, [2002])]
        for q, ch in (("Meta", "BETA"), ("Meta", "REL"), ("Rel", "BETA"), ("Beta", "REL")):
            assert dlg.autocomplete_speakers(q, channel=ch, locale="EN") == []
        rs = dlg.autocomplete_speakers("1001", channel="REL", locale="EN")
        assert [x.name for x in rs] == ["RelSpeaker"]
        bc = dlg.autocomplete_collections("Beta", channel="BETA", locale="EN")
        assert {"quest:200", "quest:201"} <= {h.collection_id for h in bc if h.collection_id}
        assert any(h.match_kind == "chapter" and h.chapter_id == 20 for h in bc)
        assert any(
            h.match_kind == "activity"
            and h.activity_id == 600
            and h.direct_collection_id == "activity_talk:600"
            for h in bc
        )
        assert dlg.autocomplete_collections("Rel", channel="BETA", locale="EN") == []
        assert dlg.autocomplete_collections("Beta", channel="REL", locale="EN") == []


def test_dialogue_service_beta_browsing_redaction_and_changelogs(tmp_path: Path) -> None:
    bdir, _ = build_beta_dialogue_bundle(tmp_path / "dlg_bundle", variant="query")
    with BundleSearcher(bdir, manifest_sha256=None) as s:
        dlg = s.dialogue
        assert dlg.has_dialogue("REL") and dlg.has_dialogue("BETA")
        bc, rc = dlg.browse_counts(channel="BETA"), dlg.browse_counts(channel="REL")
        bvals = (
            bc.chapters,
            bc.quests,
            bc.non_empty_quests,
            bc.quest_tags,
            bc.activities,
            bc.pools,
        )
        assert bvals == (1, 3, 2, 2, 1, 1) and (rc.quests, rc.non_empty_quests) == (1, 1)
        nep = dlg.list_quests(channel="BETA", locale="EN", include_empty=False)
        assert (nep.channel, nep.total) == ("BETA", 2)
        assert [(q.collection_id, q.redacted_line_count) for q in nep.quests] == [
            ("quest:200", 3),
            ("quest:201", 5),
        ]
        ch20 = dlg.get_chapter(20, channel="BETA", locale="EN")
        assert (ch20.channel, ch20.chapter.redacted_line_count) == ("BETA", 8)
        assert [(q.quest_id, q.redacted_line_count) for q in ch20.quests] == [
            (200, 3),
            (201, 5),
            (202, 0),
        ]
        assert [(x.name, x.line_count, x.is_metadata_fallback) for x in ch20.speakers] == [
            ("BetaHero", 2, False),
            ("AlphaMeta", 0, True),
            ("MetaGhost", 0, True),
        ]
        with pytest.raises(KeyError):
            dlg.get_chapter(20, channel="REL", locale="EN")
        rd = dlg.get_collection("quest:201", channel="BETA", locale="EN")
        assert (rd.channel, rd.collection.redacted_line_count) == ("BETA", 5)
        assert rd.changelog_redacted_line_count == 5
        assert [(x.name, x.line_count, x.is_metadata_fallback) for x in rd.speakers] == [
            ("AlphaMeta", 0, True),
            ("BetaHero", 0, True),
            ("MetaGhost", 0, True),
        ]
        mc = dlg.get_collection_content(
            "quest:200", channel="BETA", locale="EN", include_changes=True
        )
        assert isinstance(mc, QuestCollectionContent) and mc.channel == "BETA"
        lns = mc.subquests[0].conversations[0].lines
        assert lns[0].change is None and isinstance(lns[1].change, ModifiedChange)
        assert lns[1].change.old_doc_id == 4
        rc_ = dlg.get_collection_content(
            "quest:100", channel="REL", locale="EN", include_changes=True
        )
        assert isinstance(rc_, QuestCollectionContent)
        assert isinstance(rc_.subquests[0].conversations[0].lines[1].change, AddedChange)
        pp = dlg.get_pool_page("global_dialog", channel="BETA", locale="EN")
        assert (pp.channel, pp.total_conversations) == ("BETA", 1)
        assert pp.conversations[0].conversation_key == "global:7001"
        pw = dlg.get_pool_window("global_dialog", 700101, channel="BETA", locale="EN")
        assert (pw.channel, pw.target_conversation_key) == ("BETA", "global:7001")
        cv = dlg.get_conversation("talk:2001", channel="BETA", locale="EN")
        assert (cv.channel, cv.collection_title, cv.activity_title) == (
            "BETA",
            "Beta Mixed Quest",
            "Beta Event",
        )
        with pytest.raises(KeyError):
            dlg.get_conversation("talk:2001", channel="REL", locale="EN")
        act = dlg.get_activity(600, channel="BETA", locale="EN")
        assert (act.channel, act.title) == ("BETA", "Beta Event")
        assert (
            act.direct_talks is not None and act.direct_talks.collection_id == "activity_talk:600"
        )
        tg = dlg.get_quest_tag("BetaRedactedTag", channel="BETA", locale="EN")
        assert (tg.channel, tg.quests[0].redacted_line_count) == ("BETA", 5)
        sb = dlg.changelog_summary_counts(channel="BETA")
        sr = dlg.changelog_summary_counts(channel="REL")
        assert (
            sb.collections_chs,
            sb.collections_en,
            sb.added_speakers_chs,
            sb.added_speakers_en,
        ) == (
            3,
            3,
            3,
            3,
        )
        assert (sr.collections_en, sr.added_speakers_en) == (1, 1)
        assert {t.tag for t in dlg.changelog_quest_tags(channel="BETA", locale="EN")} == {
            "BetaMixedTag",
            "BetaRedactedTag",
        }
        cl_b = dlg.changelog(channel="BETA", locale="EN")
        assert (cl_b.channel, cl_b.from_version, cl_b.to_version) == ("BETA", "7.3", "7.3.50")
        by_id = {e.collection.collection_id: e for e in cl_b.entries}
        assert set(by_id) == {"quest:200", "quest:201", "global_dialog"}
        e200, e201 = by_id["quest:200"], by_id["quest:201"]
        assert (e200.collection.redacted_line_count, e200.redacted_line_count) == (3, 2)
        assert [(x.name, x.line_count, x.is_metadata_fallback) for x in e200.added_speakers] == [
            ("BetaHero", 1, False),
            ("MetaGhost", 0, True),
        ]
        assert [(x.name, x.line_count, x.is_metadata_fallback) for x in e201.added_speakers] == [
            ("AlphaMeta", 0, True),
            ("BetaHero", 0, True),
            ("MetaGhost", 0, True),
        ]
        cla = dlg.changelog(channel="BETA", locale="EN", change_kind="added")
        assert {e.collection.collection_id for e in cla.entries} == {
            "quest:200",
            "quest:201",
            "global_dialog",
        }
        clm = dlg.changelog(channel="BETA", locale="EN", change_kind="modified")
        assert [e.collection.collection_id for e in clm.entries] == ["quest:200"]
        cl_r = dlg.changelog(channel="REL", locale="EN")
        assert (cl_r.channel, cl_r.from_version, cl_r.to_version) == ("REL", "7.2", "7.3")
        assert [e.collection.collection_id for e in cl_r.entries] == ["quest:100"]
        cs = dlg.changelog_added_speakers(channel="BETA", locale="EN")
        assert [(x.name, x.new_line_count, x.is_metadata_fallback) for x in cs] == [
            ("BetaHero", 2, False),
            ("AlphaMeta", 0, True),
            ("MetaGhost", 0, True),
        ]
        hc = dlg.changelog_speaker_collections("BetaHero", channel="BETA", locale="EN")
        assert [
            (c.collection_id, c.new_line_count, c.modified_line_count, c.redacted_line_count)
            for c in hc
        ] == [("quest:200", 1, 1, 2), ("global_dialog", 1, 0, 2), ("quest:201", 0, 0, 5)]
        mc_ = dlg.changelog_speaker_collections("AlphaMeta", channel="BETA", locale="EN")
        assert [(c.collection_id, c.new_line_count, c.redacted_line_count) for c in mc_] == [
            ("quest:201", 0, 5)
        ]


@pytest.mark.parametrize(
    ("rel_dialogue", "beta_dialogue", "missing_channel", "present_channel"),
    [(True, False, "BETA", "REL"), (False, True, "REL", "BETA")],
)
def test_symmetric_graceful_degradation(
    tmp_path: Path,
    rel_dialogue: bool,
    beta_dialogue: bool,
    missing_channel: Channel,
    present_channel: Channel,
) -> None:
    bdir, _ = build_beta_dialogue_bundle(
        tmp_path / f"degraded_{present_channel.lower()}",
        variant="query",
        has_beta=True,
        rel_dialogue=rel_dialogue,
        beta_dialogue=beta_dialogue,
    )
    with BundleSearcher(bdir, manifest_sha256=None) as s:
        dlg, txt = s.dialogue, s.text
        assert dlg.has_dialogue(present_channel) and not dlg.has_dialogue(missing_channel)
        mc = dlg.browse_counts(channel=missing_channel)
        assert (mc.quests, mc.chapters) == (0, 0)
        assert dlg.list_collections(channel=missing_channel) == []
        assert dlg.changelog(channel=missing_channel).entries == []
        assert dlg.autocomplete_speakers("a", channel=missing_channel, locale="EN") == []
        assert dlg.autocomplete_collections("a", channel=missing_channel, locale="EN") == []
        msg = f"Dialogue filters are not available on the {missing_channel}"
        for req in (
            SearchRequest(channel=missing_channel, locale="EN", ref_kinds=["dialogue"]),
            SearchRequest(channel=missing_channel, locale="EN", speaker_name="Anyone"),
        ):
            with pytest.raises(ValueError, match=msg):
                txt.search(req)
        with pytest.raises(ValueError, match=msg):
            txt.doc_keys(
                DocKeysRequest(doc_id=2, channel=missing_channel, collection_id="quest:100")
            )
        fq = FuzzyQuery(text="Shared starlight")
        mr = txt.search(SearchRequest(channel=missing_channel, locale="EN", query=fq))
        assert (mr.total, mr.hits[0].keys[0].dialogue_refs) == (1, [])
        pr = txt.search(
            SearchRequest(channel=present_channel, locale="EN", query=fq, ref_kinds=["dialogue"])
        )
        assert (pr.total, len(pr.hits[0].keys[0].dialogue_refs)) == (1, 1)


def test_rel_only_bundle_rejects_beta_channel_on_dialogue_service(tmp_path: Path) -> None:
    bdir, _ = build_beta_dialogue_bundle(
        tmp_path / "rel_only",
        variant="query",
        has_beta=False,
        rel_dialogue=True,
        beta_dialogue=False,
    )
    with BundleSearcher(bdir, manifest_sha256=None) as s:
        assert s.dialogue.has_dialogue("REL") and not s.dialogue.has_dialogue("BETA")
        msg = "Bundle does not contain BETA channel data"
        with pytest.raises(ValueError, match=msg):
            s.dialogue.browse_counts(channel="BETA")
        with pytest.raises(ValueError, match=msg):
            s.dialogue.autocomplete_speakers("Rel", channel="BETA", locale="EN")


def test_cli_inspect_text_and_json_multi_channel_dialogue(tmp_path: Path) -> None:
    bdir, _ = build_beta_dialogue_bundle(tmp_path / "cli_bundle", variant="query")
    runner = CliRunner()
    tr = runner.invoke(cli_main, ["inspect", str(bdir)])
    assert tr.exit_code == 0, tr.output
    snips = (
        "effective_latest.rel:  textmap=7.3 readable=7.3 subtitle=7.3 dialogue=7.3",
        "effective_latest.beta: textmap=7.3.50 readable=7.3.50 subtitle=7.3.50 dialogue=7.3.50",
        "dialogue.rel:",
        "dialogue.beta:",
        "redacted=3 (10 lines)",
    )
    assert all(x in tr.output for x in snips)
    rel_line = next(line for line in tr.output.splitlines() if "dialogue.rel:" in line)
    assert "redacted=" not in rel_line
    jr = runner.invoke(cli_main, ["inspect", str(bdir), "--json"])
    assert jr.exit_code == 0, jr.output
    pl = json.loads(jr.output)
    el, dc = pl["manifest"]["effective_latest"], pl["counts"]["dialogue"]
    assert pl["ok"] is True and (el["rel"]["dialogue"], el["beta"]["dialogue"]) == ("7.3", "7.3.50")
    assert set(dc) == {"REL", "BETA"}
    assert (dc["REL"]["redacted_collections"], dc["REL"]["redacted_lines"]) == (0, 0)
    assert (dc["BETA"]["redacted_collections"], dc["BETA"]["redacted_lines"]) == (3, 10)


def test_shared_conversation_dedup_renders_channel_specific_context(tmp_path: Path) -> None:
    b = SqliteBundleBuilder(tmp_path / "shared_conv_bundle")
    b.versions(("7.3", "REL"), ("7.3.50", "BETA")).spans((1, "7.3", "7.3-7.3.50"))
    b.text_one(1, 1, "Dedup line", V73, key="k_dedup", rel_ref=3, beta_ref=3)
    b.role_types((1, "TALK_ROLE_NPC"))
    b.speaker(1, "共声", "SharedSpeaker", in_beta=1, lines_rel=1, lines_beta=1)
    for ch, tc, te in (("REL", "旧标题", "Rel Title"), ("BETA", "新标题", "Beta Title")):
        b.collection(
            ch, "quest:300", "quest", (tc, te), fam="WQ", order=300, src_id=300, lines=1, convs=1
        )
        b.quest(ch, 300)
    b.conv(10, "talk:3001", "quest:300", talk_id=3001, in_beta=1)
    b.line(
        10, 10, "quest:300", 0, 300101, "k_dedup", en=1, spk=1, rt_id=1, role_id="3001", in_beta=1
    )
    bdir, _ = b.finalize(latest_rel="7.3", latest_beta="7.3.50", previous_beta_base="7.3")
    with BundleSearcher(bdir, manifest_sha256=None) as s:
        rc = s.dialogue.get_conversation("talk:3001", channel="REL", locale="EN")
        bc = s.dialogue.get_conversation("talk:3001", channel="BETA", locale="EN")
        assert (rc.channel, rc.collection_title, rc.conversation.lines[0].text) == (
            "REL",
            "Rel Title",
            "Dedup line",
        )
        assert (bc.channel, bc.collection_title, bc.conversation.lines[0].text) == (
            "BETA",
            "Beta Title",
            "Dedup line",
        )
