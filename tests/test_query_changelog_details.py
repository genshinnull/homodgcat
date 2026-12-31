from __future__ import annotations

from pathlib import Path

from homodgcat.core import excel_localize as exl
from homodgcat.core.diff import compute_diff_blocks
from homodgcat.query import BundleSearcher
from tests._fixtures import V72, V73
from tests._sql_fixtures import SqliteBundleBuilder


def test_excel_records_field_change_kind(tmp_path: Path) -> None:
    b = SqliteBundleBuilder(tmp_path / "excel_bundle")
    b.versions(("7.2", "REL", 1, 0, 0), ("7.3", "REL", 1, 0, 0))
    b.spans((1, "7.2-7.3", "7.2-7.3"), (2, "7.3", "7.3"))
    texts = (
        (1, 2, "不变标题", "Unchanged Title", V72, "1001", 1),
        (3, 4, "新版描述", "New Desc", V73, "1002", 2),
        (5, 6, "新增补充", "Added Extra", V73, "1003", 2),
        (7, 8, "新版备注", "New Note", V73, "1004", 2),
        (9, 10, "新增记录标题", "Added Record Title", V73, "2001", 2),
        (11, 12, "新增记录描述", "Added Record Desc", V73, "2002", 2),
        (13, 14, "旧记录标题", "Unchanged Record Title", V72, "3001", 1),
    )
    for c, e, ct, et, v, tk, sp in texts:
        b.text_pair(c, e, ct, et, v, key=tk, span_id=sp, in_beta=0, beta_ref=0)

    payload = [
        {
            "id": 101,
            "titleTextMapHash": 1001,
            "descTextMapHash": 1002,
            "extraTextMapHash": 1003,
            "fallbackTextMapHash": 1004,
        },
        {
            "id": 102,
            "titleTextMapHash": 2001,
            "descTextMapHash": 2002,
        },
        {
            "id": 103,
            "titleTextMapHash": 3001,
        },
    ]
    raw = exl.format_canonical_excel_json(payload)
    lines = raw.decode("utf-8").splitlines()
    spans = exl.find_top_level_record_spans(lines)
    lh: list[tuple[int, str]] = []
    line_by_key: dict[str, int] = {}
    for ln, line in enumerate(lines, 1):
        for tk in ("1001", "1002", "1003", "1004", "2001", "2002", "3001"):
            if line.rstrip(",").endswith(f": {tk}"):
                lh.append((ln, tk))
                line_by_key[tk] = ln
    fname = "TestItemsExcelConfigData"
    b.insert(
        "excel_files",
        {
            "file_id": 1,
            "filename": fname,
            "filename_lower": fname.lower(),
            "first_seen_code": V72,
            "in_rel": 1,
            "in_beta": 0,
            "line_count_rel": len(lines),
            "hash_count_rel": len(lh),
            "record_count_rel": len(payload),
            "byte_size_rel": len(raw),
        },
    )
    b.ins(
        "excel_file_contents",
        (1, "REL", exl.compress_excel_bytes(raw), exl.encode_line_hashes(lh)),
    )
    diff_blob = exl.ExcelDiffBlob(
        id_field="id",
        records=[
            exl.ExcelDiffRecord(
                change_kind="modified",
                record_id="101",
                new_line=spans[0][0],
                fields=[
                    exl.UnchangedExcelField(
                        field="titleTextMapHash",
                        text_key="1001",
                        text="不变标题",
                        new_line=line_by_key["1001"],
                    ),
                    exl.ModifiedExcelField(
                        field="descTextMapHash",
                        old_text_key="1002",
                        new_text_key="1002",
                        diff=compute_diff_blocks("旧版描述", "新版描述", locale="CHS"),
                        new_line=line_by_key["1002"],
                    ),
                    exl.AddedExcelField(
                        field="extraTextMapHash",
                        text_key="1003",
                        text="新增补充",
                        new_line=line_by_key["1003"],
                    ),
                    exl.ModifiedExcelField(
                        field="fallbackTextMapHash",
                        old_text_key="1004",
                        new_text_key="1004",
                        diff=compute_diff_blocks("旧版备注", "新版备注", locale="CHS"),
                        new_line=None,
                    ),
                ],
            ),
            exl.ExcelDiffRecord(
                change_kind="added",
                record_id="102",
                new_line=spans[1][0],
                fields=[
                    exl.AddedExcelField(
                        field="titleTextMapHash",
                        text_key="2001",
                        text="新增记录标题",
                        new_line=line_by_key["2001"],
                    ),
                    exl.AddedExcelField(
                        field="descTextMapHash",
                        text_key="2002",
                        text="新增记录描述",
                        new_line=line_by_key["2002"],
                    ),
                ],
            ),
        ],
    )
    b.ins(
        "excel_changelogs",
        ("REL", 0, fname, "modified", 1, 0, 1, exl.encode_excel_diff_blob(diff_blob)),
    )
    bdir, _ = b.finalize(latest_rel="7.3", previous_rel="7.2")

    with BundleSearcher(bdir, manifest_sha256=None) as s:
        res = s.excel.get_records(fname, channel="REL", locale="CHS")
        by_id = {r.record_id: r for r in res.records}
        r101, r102, r103 = by_id["101"], by_id["102"], by_id["103"]
        assert (r101.change_kind, r102.change_kind, r103.change_kind) == (
            "modified",
            "added",
            None,
        )
        assert {f.field: f.change_kind for f in r101.text_fields} == {
            "titleTextMapHash": None,
            "descTextMapHash": "modified",
            "extraTextMapHash": "added",
            "fallbackTextMapHash": "modified",
        }
        assert {f.field: f.change_kind for f in r102.text_fields} == {
            "titleTextMapHash": None,
            "descTextMapHash": None,
        }
        assert {f.field: f.change_kind for f in r103.text_fields} == {
            "titleTextMapHash": None,
        }

        raw_res = s.excel.get_records(fname, channel="REL", locale="CHS", query="1002", scope="raw")
        assert len(raw_res.records) == 1
        assert {f.field: f.change_kind for f in raw_res.records[0].text_fields} == {
            "titleTextMapHash": None,
            "descTextMapHash": "modified",
            "extraTextMapHash": "added",
            "fallbackTextMapHash": "modified",
        }


def test_dialogue_detail_changelog_status(tmp_path: Path) -> None:
    b = SqliteBundleBuilder(tmp_path / "dlg_cl_bundle")
    b.versions(("7.2", "REL", 1, 0, 0), ("7.3", "REL", 1, 0, 0))
    b.spans((1, "7.2-7.3", "7.2-7.3"), (2, "7.3", "7.3"))
    b.text_pair(1, 2, "测试台词", "Test line", V73, key="tk_1", in_beta=0, beta_ref=0)
    b.role_types((1, "TALK_ROLE_NPC"))
    b.speaker(1, "派蒙", "Paimon", roles_rel=["TALK_ROLE_NPC"], role_ids_rel=[1005], lines_rel=1)

    b.activity("REL", 301, "新增活动", "New Event", is_new=1)
    b.activity("REL", 302, "变更活动", "Changed Event", is_new=0)
    b.activity("REL", 303, "无变更活动", "Unchanged Event", is_new=0)

    b.chapter(
        "REL",
        101,
        "AQ",
        group_id=100,
        num=("第一幕", "Act I"),
        title=("新章", "New Ch"),
        quests=1,
        lines=1,
        is_new=1,
    )
    b.chapter(
        "REL",
        102,
        "AQ",
        group_id=100,
        num=("第二幕", "Act II"),
        title=("改章", "Mod Ch"),
        quests=2,
        lines=2,
        is_new=0,
    )
    b.chapter(
        "REL",
        103,
        "AQ",
        group_id=100,
        num=("第三幕", "Act III"),
        title=("旧章", "Old Ch"),
        quests=1,
        lines=1,
        is_new=0,
    )

    b.chapter(
        "REL",
        201,
        "WQ",
        num=("序", "Prologue"),
        title=("系列一", "Series 1"),
        quests=1,
        lines=1,
        is_new=1,
    )
    b.chapter(
        "REL",
        202,
        "WQ",
        num=("承", "Part 2"),
        title=("系列二", "Series 2"),
        quests=2,
        lines=2,
        is_new=0,
    )
    b.chapter(
        "REL",
        203,
        "WQ",
        num=("合", "Part 3"),
        title=("系列三", "Series 3"),
        quests=1,
        lines=1,
        is_new=0,
    )

    quests_spec = (
        (1001, "AQ", 1, "新任务1", "New Q1", 101, 0, None, "TAG_ALL_NEW", 301),
        (1002, "AQ", 2, "修改任务", "Mod Q", 102, 0, None, "TAG_MIXED", 302),
        (1003, "AQ", 3, "未变任务", "Old Q", 102, 1, None, "TAG_MIXED", 302),
        (1004, "AQ", 4, "旧任务", "Old Q4", 103, 0, None, "TAG_NONE", 303),
        (2001, "WQ", 5, "系列新任务", "Ser New Q", 201, 0, 500, "TAG_PARTIAL_NEW", 301),
        (2002, "WQ", 6, "系列改任务", "Ser Mod Q", 202, 0, 500, None, 302),
        (2003, "WQ", 7, "系列旧任务", "Ser Old Q", 202, 1, 500, "TAG_PARTIAL_NEW", None),
        (2004, "WQ", 8, "系列无变任务", "Ser Old Q2", 203, 0, 500, None, 303),
        (2005, "WQ", 9, "系列仅中文新", "Ser CHS New", None, 0, 500, None, None),
    )
    for qid, fam, ord_, tc, te, chid, seq, ser, tag, aid in quests_spec:
        b.collection(
            "REL",
            f"quest:{qid}",
            "quest",
            (tc, te),
            fam=fam,
            order=ord_,
            src_id=qid,
            lines=1,
            convs=1,
        )
        b.quest("REL", qid, chapter_id=chid, seq=seq, series=ser, tag=tag, activity_id=aid)

    for aid, tc, te in (
        (301, "新活动直属对话", "New Event Talks"),
        (302, "改活动直属对话", "Changed Event Talks"),
        (303, "旧活动直属对话", "Old Event Talks"),
    ):
        b.collection(
            "REL",
            f"activity_talk:{aid}",
            "activity_talk",
            (tc, te),
            order=aid,
            src_id=aid,
            lines=1,
            convs=1,
        )

    b.activity_links(
        ("REL", 301, "chapter", "101"),
        ("REL", 301, "quest", "1001"),
        ("REL", 301, "activity_talk", "activity_talk:301"),
        ("REL", 302, "chapter", "102"),
        ("REL", 302, "quest", "1002"),
        ("REL", 302, "quest", "1003"),
        ("REL", 302, "activity_talk", "activity_talk:302"),
        ("REL", 303, "chapter", "103"),
        ("REL", 303, "quest", "1004"),
        ("REL", 303, "activity_talk", "activity_talk:303"),
    )

    b.cl_coll("REL", "quest:1001", 1, new_chs=1, new_en=1)
    b.cl_coll("REL", "quest:1002", 0, mod_chs=1, mod_en=0)
    b.cl_coll("REL", "quest:2001", 1, new_chs=1, new_en=1)
    b.cl_coll("REL", "quest:2002", 0, mod_chs=1, mod_en=1)
    b.cl_coll("REL", "quest:2005", 1, new_chs=1, new_en=0)
    b.cl_coll("REL", "activity_talk:301", 1, new_chs=1, new_en=1)
    b.cl_coll("REL", "activity_talk:302", 0, mod_chs=1, mod_en=0)

    bdir, _ = b.finalize(latest_rel="7.3", previous_rel="7.2")

    with BundleSearcher(bdir, manifest_sha256=None) as s:
        dlg = s.dialogue

        ch_list_chs = {c.chapter_id: c.changelog_status for c in dlg.list_chapters(locale="CHS")}
        ch_list_en = {c.chapter_id: c.changelog_status for c in dlg.list_chapters(locale="EN")}
        assert ch_list_chs == {
            101: "new",
            102: "changed",
            103: None,
            201: "new",
            202: "changed",
            203: None,
        }
        assert ch_list_en == {
            101: "new",
            102: None,
            103: None,
            201: "new",
            202: "changed",
            203: None,
        }

        c102_chs = dlg.get_chapter(102, locale="CHS")
        assert c102_chs.chapter.changelog_status == "changed"
        assert [(q.quest_id, q.changelog_status) for q in c102_chs.quests] == [
            (1002, "changed"),
            (1003, None),
        ]
        assert c102_chs.sibling_relation == "group"
        assert [(x.chapter_id, x.changelog_status) for x in c102_chs.sibling_chapters] == [
            (101, "new"),
            (102, "changed"),
            (103, None),
        ]
        assert [(a.activity_id, a.changelog_status) for a in c102_chs.activities] == [
            (302, "changed")
        ]

        c102_en = dlg.get_chapter(102, locale="EN")
        assert c102_en.chapter.changelog_status is None
        assert [(q.quest_id, q.changelog_status) for q in c102_en.quests] == [
            (1002, None),
            (1003, None),
        ]
        assert [(x.chapter_id, x.changelog_status) for x in c102_en.sibling_chapters] == [
            (101, "new"),
            (102, None),
            (103, None),
        ]
        assert [(a.activity_id, a.changelog_status) for a in c102_en.activities] == [(302, None)]

        c101_chs = dlg.get_chapter(101, locale="CHS")
        assert c101_chs.chapter.changelog_status == "new"
        assert [(q.quest_id, q.changelog_status) for q in c101_chs.quests] == [(1001, "new")]
        assert [(a.activity_id, a.changelog_status) for a in c101_chs.activities] == [(301, "new")]

        c201_chs = dlg.get_chapter(201, locale="CHS")
        assert c201_chs.chapter.changelog_status == "new"
        assert c201_chs.sibling_relation == "series"
        assert [(x.chapter_id, x.changelog_status) for x in c201_chs.sibling_chapters] == [
            (201, "new"),
            (202, "changed"),
            (203, None),
        ]

        ser_chs = dlg.get_quest_series(500, locale="CHS")
        assert ser_chs.series.changelog_status == "changed"
        assert [(q.quest_id, q.changelog_status) for q in ser_chs.quests] == [
            (2001, "new"),
            (2002, "changed"),
            (2003, None),
            (2004, None),
            (2005, "new"),
        ]
        assert [(a.activity_id, a.changelog_status) for a in ser_chs.activities] == [
            (301, "new"),
            (302, "changed"),
            (303, None),
        ]

        ser_en = dlg.get_quest_series(500, locale="EN")
        assert ser_en.series.changelog_status == "changed"
        assert [(q.quest_id, q.changelog_status) for q in ser_en.quests] == [
            (2001, "new"),
            (2002, "changed"),
            (2003, None),
            (2004, None),
            (2005, None),
        ]
        assert [(a.activity_id, a.changelog_status) for a in ser_en.activities] == [
            (301, "new"),
            (302, None),
            (303, None),
        ]

        act_list_chs = {
            a.activity_id: a.changelog_status for a in dlg.list_activities(locale="CHS")
        }
        act_list_en = {a.activity_id: a.changelog_status for a in dlg.list_activities(locale="EN")}
        assert act_list_chs == {301: "new", 302: "changed", 303: None}
        assert act_list_en == {301: "new", 302: None, 303: None}

        a301 = dlg.get_activity(301, locale="CHS")
        assert a301.changelog_status == "new"
        assert [(c.chapter_id, c.changelog_status) for c in a301.chapters] == [(101, "new")]
        assert [(q.collection_id, q.changelog_status) for q in a301.quests] == [
            ("quest:1001", "new")
        ]
        assert a301.direct_talks is not None and a301.direct_talks.changelog_status == "new"

        a302_chs = dlg.get_activity(302, locale="CHS")
        assert a302_chs.changelog_status == "changed"
        assert [(c.chapter_id, c.changelog_status) for c in a302_chs.chapters] == [(102, "changed")]
        assert [(q.collection_id, q.changelog_status) for q in a302_chs.quests] == [
            ("quest:1002", "changed"),
            ("quest:1003", None),
        ]
        assert (
            a302_chs.direct_talks is not None
            and a302_chs.direct_talks.changelog_status == "changed"
        )

        a302_en = dlg.get_activity(302, locale="EN")
        assert a302_en.changelog_status is None
        assert [(c.chapter_id, c.changelog_status) for c in a302_en.chapters] == [(102, None)]
        assert [(q.collection_id, q.changelog_status) for q in a302_en.quests] == [
            ("quest:1002", None),
            ("quest:1003", None),
        ]
        assert a302_en.direct_talks is not None and a302_en.direct_talks.changelog_status is None

        a303 = dlg.get_activity(303, locale="CHS")
        assert a303.changelog_status is None
        assert [(c.chapter_id, c.changelog_status) for c in a303.chapters] == [(103, None)]
        assert [(q.collection_id, q.changelog_status) for q in a303.quests] == [
            ("quest:1004", None)
        ]
        assert a303.direct_talks is not None and a303.direct_talks.changelog_status is None

        tag_list_chs = {t.tag: t.changelog_status for t in dlg.list_quest_tags(locale="CHS")}
        tag_list_en = {t.tag: t.changelog_status for t in dlg.list_quest_tags(locale="EN")}
        assert tag_list_chs == {
            "TAG_ALL_NEW": "new",
            "TAG_PARTIAL_NEW": "changed",
            "TAG_MIXED": "changed",
            "TAG_NONE": None,
        }
        assert tag_list_en == {
            "TAG_ALL_NEW": "new",
            "TAG_PARTIAL_NEW": "changed",
            "TAG_MIXED": None,
            "TAG_NONE": None,
        }

        t_all = dlg.get_quest_tag("TAG_ALL_NEW", locale="CHS")
        assert t_all.changelog_status == "new"
        assert [(q.quest_id, q.changelog_status) for q in t_all.quests] == [(1001, "new")]

        t_part = dlg.get_quest_tag("TAG_PARTIAL_NEW", locale="CHS")
        assert t_part.changelog_status == "changed"
        assert [(q.quest_id, q.changelog_status) for q in t_part.quests] == [
            (2001, "new"),
            (2003, None),
        ]

        t_mix_chs = dlg.get_quest_tag("TAG_MIXED", locale="CHS")
        assert t_mix_chs.changelog_status == "changed"
        assert [(q.quest_id, q.changelog_status) for q in t_mix_chs.quests] == [
            (1002, "changed"),
            (1003, None),
        ]

        t_mix_en = dlg.get_quest_tag("TAG_MIXED", locale="EN")
        assert t_mix_en.changelog_status is None
        assert [(q.quest_id, q.changelog_status) for q in t_mix_en.quests] == [
            (1002, None),
            (1003, None),
        ]

        t_none = dlg.get_quest_tag("TAG_NONE", locale="CHS")
        assert t_none.changelog_status is None
        assert [(q.quest_id, q.changelog_status) for q in t_none.quests] == [(1004, None)]
