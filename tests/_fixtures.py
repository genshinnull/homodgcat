from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Self

import msgspec
import pytest
from filelock import FileLock

from homodgcat.bundle import models as bm
from homodgcat.bundle.manifest import read_manifest_with_sha256
from homodgcat.config import models as cm
from homodgcat.core.types import Channel, Locale, TextSource
from homodgcat.core.version import encode_version, parse_version
from homodgcat.dialogue import assembler as da
from homodgcat.dialogue import models as dm
from homodgcat.pipeline import builder as pb_mod
from homodgcat.schemas import models as sm
from homodgcat.schemas.loader import save_field_mapping
from homodgcat.sources.base import filter_files_by_prefix, normalize_rel_path
from homodgcat.sources.timeline import Snapshot
from homodgcat.text.models import TextPipelineResult

type VersionSpec = str | tuple[str, bool] | tuple[str, bool, bool]
type RepoCommits = Sequence[tuple[str, Mapping[str, str | bytes]]]
type Loc = Locale
type Src = TextSource
type StrMap = Mapping[str, str]
type ExcSpec = type[BaseException] | tuple[type[BaseException], ...]
type DtList = list[bm.DistinctTextRow]
type TrList = list[bm.TextRecordRow]
type DlgIn = pb_mod.DialogueInput

V71, V72, V7250 = encode_version("7.1"), encode_version("7.2"), encode_version("7.2.50")
V73, V7350 = encode_version("7.3"), encode_version("7.3.50")
LOW_SCHEMA_CFG = sm.ResolverConfig(
    min_readable_rows=1, min_doc_join_matches=1, min_textmap_matches=1, min_talk_title_hits=1
)

TM_STABLE_RUBY, TM_MODIFIED, TM_ADDED_REL, TM_ADDED_BETA = 100_001, 100_002, 100_003, 100_004
TM_SHARED_EXCEL, TM_SHARED_DIALOGUE, TM_WHITESPACE = 100_005, 100_006, 100_007
TM_RICH_NORMALIZE, TM_HIGHLIGHT, TM_MTM_HERO_M, TM_MTM_HERO_F = 100_008, 100_009, 101_101, 101_102
TM_DOC_EXCLUSIVE, TM_DOC_WEAPON, TM_WEAPON_NAME = 101_110, 101_111, 101_112
TM_RELIQUARY_NAME, TM_COSTUME_NAME, TM_FLYCLOAK_NAME = 101_113, 101_114, 101_115
NPC_AMBER, NPC_KAEYA, NPC_PAIMON, GADGET_SIGN = 2001, 2002, 2003, 3001
NPC_BETA_ONLY, NPC_BETA_META, CHAPTER_ID, ACTIVITY_ID = 2004, 2005, 1001, 5001
TM_NPC_AMBER, TM_NPC_KAEYA, TM_NPC_PAIMON, TM_GADGET_SIGN = 101_201, 101_202, 101_203, 101_204
TM_NPC_BETA_ONLY, TM_NPC_BETA_META, TM_OVERRIDE_MYSTERY = 101_208, 101_209, 101_205
TM_TITLE_KNIGHT, TM_SPEAKER_REMINDER, MQ_AQ_START, MQ_AQ_END = 101_206, 101_207, 101, 102
MQ_WQ_SOLO, MQ_COOP, MQ_BETA_NEW, MQ_BETA_REDACTED = 201, 301, 401, 402
ANECDOTE_EXISTING_ID, ANECDOTE_NEW_ID = 7001, 7002
STORYBOARD_EXISTING_ID, STORYBOARD_NEW_ID = 8001, 8002
TM_DL_AQ_1, TM_DL_AQ_2, TM_DL_AQ_CHOICE_A, TM_DL_AQ_CHOICE_B = 101_401, 101_402, 101_403, 101_404
TM_DL_AQ_NEW_LINE, TM_DL_AQ_NEW_CONV, TM_DL_QUEST_EMBED = 101_405, 101_406, 101_407
TM_DL_WQ_1, TM_DL_COOP_1, TM_DL_ACT_1, TM_DL_ANEC_OLD = 101_408, 101_409, 101_410, 101_411
TM_DL_ANEC_NEW, TM_DL_UNLINKED, TM_DL_GLOBAL_1, TM_DL_GLOBAL_2 = 101_412, 101_413, 101_414, 101_415
TM_DL_GLOBAL_SOLO, TM_DL_REM_1, TM_DL_REM_2, TM_DL_REM_SOLO = 101_416, 101_417, 101_418, 101_419
TM_DL_GADGET_LINK, TM_CH_TITLE, TM_CH_NUM, TM_SQ_DESC = 101_420, 101_301, 101_302, 101_311
TM_DL_BETA_MOD_REF, TM_DL_BETA_REDACTED_HASH, TM_SQ_STEP = 101_421, 999_991, 101_312
TM_ACT_NAME, TM_MQ_WQ_TITLE, TM_MQ_AQ_START_TITLE = 101_313, 101_307, 101_303
TM_MQ_AQ_START_DESC, TM_MQ_WQ_DESC, TM_MQ_AQ_END_TITLE = 101_304, 101_308, 101_305
TM_MQ_AQ_END_DESC, TM_MQ_COOP_TITLE, TM_MQ_COOP_DESC = 101_306, 101_309, 101_310
TM_ANEC_OLD_TITLE, TM_ANEC_OLD_DESC, TM_ANEC_NEW_TITLE = 101_314, 101_315, 101_316
TM_ANEC_NEW_DESC, TM_MQ_BETA_NEW_TITLE, TM_MQ_BETA_NEW_DESC = 101_317, 101_318, 101_319
TM_MQ_BETA_RED_TITLE, TM_MQ_BETA_RED_DESC = 101_320, 101_321

_STABLE_CHS = "风起之地{RUBY#S风神}温迪的<i>低语</i>"
_STABLE_EN = "Windrise whisper of Venti{RUBY#DAnemo} in <i>breeze</i>"
_RICH_CHS = (
    "#{NICKNAME}与{REALNAME[ID(1)]}和{M#他}{F#她}"
    "{LAYOUT_PC#按下E}{LAYOUT_PS#按下L1}{PLAYERAVATAR#SEXPRO[HERO_M|HERO_F]}"
)
_RICH_EN = (
    "#{NICKNAME} and {REALNAME[ID(1)]} with {M#he}{F#she} "
    "{LAYOUT_PC#Press E}{LAYOUT_PS#Press L1} {PLAYERAVATAR#SEXPRO[HERO_M|HERO_F]}"
)
_TM_RAW = f"""\
100001\t{_STABLE_CHS}\t{_STABLE_EN}
100005\t星海共鸣\tStarlight Resonance||100006\t星海共鸣\tStarlight Resonance
100009\t咖啡与<i>荧</i>的晨光\tCaf\u0065\u0301 and <i>Lumine</i> running dawn
101101\t哥哥\tBrother||101102\t妹妹\tSister||101110\t风之史诗\tChronicle of Wind
101111\t武器典籍\tArmory Compendium||101112\t天空之刃\tSkyward Blade
101113\t翠绿之影\tViridescent Venerer||101114\t海风之梦\tSea Breeze Dandelion
101115\t初始之翼\tWings of First Flight||101201\t安柏\tAmber||101202\t凯亚\tKaeya
101203\t派蒙\tPaimon||101204\t木质路牌\tWooden Signpost||101206\t侦察骑士\tOutrider
101205\t神秘骑手\tMysterious Outrider||101207\t吟游诗人\tBard
101301\t捕风的异乡人\tThe Outlander Who Caught the Wind||101302\t序章 第一幕\tPrologue: Act I
101303\t风起鹤归\tWindborne Arrival||101305\t龙灾落幕\tStormterror Calmed
101304\t踏上蒙德城外的微风之路，寻找失散的亲人。\t\
Walk the breezy road outside Mondstadt to find your twin.
101306\t平息风魔龙之乱并见证西风骑士团的誓言。\t\
Settle the dragon crisis and witness the Knights' vow.
101307\t荒野委托\tWilderness Commission||101309\t安柏的邀约\tAmber's Hangout
101308\t调查野外遗迹中的异常风元素波动。\t\
Investigate unusual Anemo fluctuations near ancient ruins.
101310\t与安柏一同巡逻风起地并练习滑翔。\tPatrol Windrise with Amber and practice gliding.
101311\t与安柏交谈\tTalk to Amber||101312\t前往城门广场\tHead to the city gate
101313\t风花节庆典\tWindblume Festival||101314\t城门轶事\tGate Anecdote
101315\t骑士团成员在清晨城门前记录下的一段温暖日常趣闻。\t\
A warm everyday tale recorded at the morning city gate by knights.
101316\t酒馆夜话\tTavern Night Tale||101402\t前面的风声有些异样。\tThe wind ahead sounds strange.
101317\t夜幕降临后在天使的馈赠酒馆里听到的全新传说故事。\t\
A brand-new legend overheard at Angel's Share tavern after dusk.
101401\t欢迎来到蒙德城，{{NICKNAME}}！\tWelcome to Mondstadt, {{NICKNAME}}!
101403\t我们一起去调查吧。\tLet us investigate together.
101404\t先回城汇报情况。\tReport back to headquarters first.
101405\t这是七点二新增的对话行。\tThis line was added in seven point two.
101406\t这是七点二新增的完整会话。\tThis entire conversation was added in seven point two.
101407\t任务内嵌对话节点。\tEmbedded quest dialog node.
101408\t野外遗迹发现古老铭文。\tAncient runes discovered in the ruins.
101409\t今天的风向很适合滑翔！\tToday's wind is perfect for gliding!
101410\t祝大家风花节快乐！\tHappy Windblume Festival everyone!
101411\t早安，今天巡逻一切正常。\tGood morning, patrol is clear.
101412\t今晚的蒲公英酒格外香醇。\tTonight's dandelion wine smells wonderful.
101413\t路边闲聊：听说果酒湖很美。\tStreet chatter: Cider Lake looks calm.
101414\t全局对话第一句。\tGlobal dialog line one.||101415\t全局对话第二句。\tGlobal dialog line two.
101416\t单行全局语音。\tSolo global voice line.
101417\t微风拂过草原。\tA gentle breeze crosses the meadow.
101418\t远方传来琴声。\tLyre music echoes from afar.
101419\t独行提醒语音。\tStandalone reminder bark.
101420\t路牌上刻着蒙德城的方向。\tThe signpost points toward Mondstadt."""
_BETA_RAW = """\
101208\t测试先驱\tBeta Vanguard||101209\t隐秘观察者\tHidden Observer
101318\t测试新章\tBeta New Chapter||101319\t测试服新增任务说明。\tBeta added quest description.
101320\t保密章节\tRedacted Chapter||101321\t保密任务说明。\tRedacted quest description."""
_GIT_S = (
    "-c user.name=Test -c user.email=test@example.com "
    "-c commit.gpgsign=false -c tag.gpgsign=false -c core.hooksPath=/dev/null"
)
_MQ_COLS = (
    "id chapterId series type mainQuestTag activityId "
    "suggestTrackMainQuestList titleTextMapHash descTextMapHash"
)
_TK_PATH = "ExcelBinOutput/TalkExcelConfigData_Main.json"
_DN_C = "id nextDialogs talkRole talkContentTextMapHash talkRoleNameTextMapHash talkShowType"
_QB_S = (
    "xrefs:excel_refs cl:changelog_entries ef:excel_files "
    "ec:excel_file_contents ed:excel_diffs rt:readable_titles"
)
_QB_MAP = {a: b for p in _QB_S.split() for a, b in (p.split(":"),)}
_K_VER = "seq_idx code label channel has_textmap has_readable has_subtitle"
_K_DT = (
    "doc_id locale text_source text version_mask value_first_seen_seq "
    "in_latest_rel in_latest_beta has_rel"
)
_K_TR = (
    "doc_id locale text_source text_key version_mask pair_first_seen_seq "
    "in_latest_rel in_latest_beta has_rel"
)
_legacy_dt_specs: dict[int, tuple[int, int | None]] = {}
_legacy_tr_specs: dict[int, tuple[int, int | None, str | None, str | None]] = {}
_K_CL = "channel locale text_source text_key change_kind old_doc_id new_doc_id"
_K_XR = (
    "text_key filename in_rel in_beta first_line_rel match_count_rel "
    "first_line_beta match_count_beta"
)
_K_PR = (
    "versions distinct_texts text_records readable_titles excel_files excel_refs "
    "changelog_entries latest_rel_code previous_rel_code latest_beta_code "
    "previous_beta_base_code effective_latest_rel effective_latest_beta"
)


def assert_raises(
    exc: ExcSpec, fn: Callable[..., object], *args: object, match: str | None = None, **kw: object
) -> BaseException:
    with pytest.raises(exc, match=match) as info:
        fn(*args, **kw)
    return info.value


def default_substitutions() -> cm.SubstitutionTable:
    e = cm.SubstitutionEntry
    rn = {"1": e(chs="流浪者", en="Wanderer"), "2": e(chs="小家伙", en="Little Guy")}
    ph = cm.PlaceholderSubstitutions(nickname=e(chs="旅行者", en="Traveler"), realnames=rn)
    tr_ = cm.TalkRoleSubstitutions(e(chs="旅行者", en="Traveler"), e(chs="反主", en="Twin"))
    return cm.SubstitutionTable(placeholders=ph, talk_roles=tr_)


def default_substitutions_dict() -> dict[str, object]:
    res = msgspec.to_builtins(default_substitutions())
    assert isinstance(res, dict)
    return {str(k): v for k, v in res.items()}


def j(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=False)


def row(keys: str, vals: Sequence[object]) -> dict[str, object]:
    return dict(zip(keys.split(), vals, strict=True))


def rows(keys: str, specs: Sequence[Sequence[object]]) -> str:
    cols = keys.split()
    return j([dict(zip(cols, r, strict=True)) for r in specs])


def write_json(path: Path, payload: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def snap(files: Mapping[str, object], version: str = "7.3") -> Snapshot:
    ver, rdr = parse_version(version), MemoryReader(files)
    return Snapshot(ver, 0, rdr, rdr, False, ver)


def git_run(repo_dir: Path, *args: str) -> str:
    cmd = ["git", "-C", str(repo_dir), *_GIT_S.split(), *args]
    res = subprocess.run(cmd, check=True, capture_output=True, text=True, encoding="utf-8")
    return res.stdout.strip()


def make_git_repo(repo_dir: Path, commits: RepoCommits) -> list[str]:
    repo_dir.mkdir(parents=True, exist_ok=True)
    init = ["git", "init", "-q", "-b", "main", str(repo_dir)]
    subprocess.run(init, check=True, capture_output=True)
    if not commits:
        return []
    chunks: list[bytes] = []
    for idx, (msg, files) in enumerate(commits, 1):
        mb, who = msg.encode(), f"Test <test@example.com> {1_700_000_000 + idx} +0000"
        hdr = (
            f"commit refs/heads/main\nmark :{idx}\nauthor {who}\ncommitter {who}\ndata {len(mb)}\n"
        )
        chunks.extend((hdr.encode(), mb + b"\n"))
        if idx > 1:
            chunks.append(f"from :{idx - 1}\ndeleteall\n".encode())
        for rel, body in files.items():
            raw = body if isinstance(body, bytes) else body.encode()
            p = normalize_rel_path(rel).replace("\\", "\\\\").replace('"', '\\"')
            qp = f'"{p.replace(chr(10), "\\n").replace(chr(13), "\\r").replace(chr(9), "\\t")}"'
            chunks.extend((f"M 100644 inline {qp}\ndata {len(raw)}\n".encode(), raw + b"\n"))
    cmd = ["git", "-C", str(repo_dir), "fast-import", "--quiet"]
    subprocess.run(cmd, input=b"".join(chunks), check=True, capture_output=True)
    out = git_run(repo_dir, "rev-list", "--reverse", "HEAD")
    return out.splitlines() if out else []


def make_multi_repo_timeline(
    tmp_path: Path, *, rel: RepoCommits, beta: RepoCommits = (), beta_readable: RepoCommits = ()
) -> tuple[Path, Path]:
    sources, reg = dict[str, str](), dict[str, object]()
    specs: tuple[tuple[str, str, Channel, RepoCommits], ...] = (
        ("rel", cm.REL_CURRENT_SOURCE_ID, "REL", rel),
        ("beta", "beta-primary", "BETA", beta),
        ("beta_readable", cm.BETA_READABLE_SOURCE_ID, "BETA", beta_readable),
    )
    for dname, sid, ch, commits in specs:
        if commits:
            rdir = tmp_path / dname
            cmap = dict(zip((v for v, _ in commits), make_git_repo(rdir, commits), strict=True))
            sources[sid], reg[sid] = str(rdir), {"kind": "git", "channel": ch, "commits": cmap}
    s_p, r_p = tmp_path / "sources.json", tmp_path / "registry.json"
    return write_json(s_p, sources), write_json(r_p, reg)


def shared_fixture_dir(
    tmp_path_factory: pytest.TempPathFactory, name: str, builder: Callable[[Path], object]
) -> Path:
    base = tmp_path_factory.getbasetemp()
    root = (base.parent if os.environ.get("PYTEST_XDIST_WORKER") else base) / "_shared"
    root.mkdir(parents=True, exist_ok=True)
    target, ready, failed = root / name, root / f".{name}.ready", root / f".{name}.failed"
    if ready.is_file():
        return target
    with FileLock(str(root / f".{name}.lock")):
        if ready.is_file():
            return target
        if failed.is_file():
            detail = failed.read_text(encoding="utf-8").strip()
            raise RuntimeError(f"Shared fixture {name!r} failed in another worker: {detail}")
        try:
            if target.exists():
                shutil.rmtree(target)
            target.mkdir(parents=True, exist_ok=True)
            builder(target)
            ready.write_bytes(b"1")
        except BaseException as exc:
            failed.write_text(f"{type(exc).__name__}: {exc}\n", encoding="utf-8")
            raise
    return target


def canonical_field_mapping(
    version: str,
    *,
    include_dialogue: bool = True,
    overrides: Mapping[str, StrMap] | None = None,
    subset: Collection[str] | None = None,
    for_files: Mapping[str, object] | None = None,
    required_element_keys: Mapping[str, tuple[str, ...]] | None = None,
) -> sm.FieldMapping:
    tables = dict(sm.CORE_TEXT_TABLES) | (dict(sm.DIALOGUE_SOURCES) if include_dialogue else {})
    fkeys = set(for_files) if for_files is not None else None
    sources: dict[str, sm.SourceFieldMapping] = {}
    for src, fields in tables.items():
        if subset is not None and src not in subset:
            continue
        if fkeys is not None and src in sm.OPTIONAL_DIALOGUE_SOURCES:
            is_xl, pfx = src.startswith("ExcelBinOutput/"), src.split("*", 1)[0]
            if (is_xl and src not in fkeys) or (
                not is_xl and not any(p.startswith(pfx) for p in fkeys)
            ):
                continue
        ov = overrides.get(src, {}) if overrides else {}
        fmap = {c: c.rpartition(".")[2] for c in fields} | dict(ov)
        req = required_element_keys.get(src, ()) if required_element_keys else ()
        sources[src] = sm.SourceFieldMapping(fields=fmap, required_element_keys=req)
    return sm.FieldMapping(version=version, sources=sources)


def build_snapshot_files(
    version: str, *, include_dialogue: bool = True, pad_for_schema_cli: bool = False
) -> dict[str, str]:
    mod = {
        "7.1": ("旧版蒙德诗歌", "Old Mondstadt ballad"),
        "7.2.50": ("测试版初稿蒙德诗歌", "Beta draft Mondstadt ballad"),
        "7.2.51": ("测试版修订蒙德诗歌", "Beta revised Mondstadt ballad"),
    }.get(version, ("新版蒙德诗歌", "New Mondstadt ballad"))
    chs, en = dict[str, str](), dict[str, str]()
    raw_tm: list[Sequence[str]] = [
        p.split("\t") for line in _TM_RAW.splitlines() for p in line.split("||")
    ]
    raw_tm += [
        (str(TM_MODIFIED), *mod),
        (str(TM_WHITESPACE), "   \n\t  ", "   \n\t  "),
        (str(TM_RICH_NORMALIZE), _RICH_CHS, _RICH_EN),
    ]
    for tid, cv, ev in sorted(raw_tm, key=lambda r: int(r[0])):
        chs[tid], en[tid] = cv, ev
    if version != "7.1":
        chs[str(TM_ADDED_REL)] = "七点二新篇章：风花之歌"
        en[str(TM_ADDED_REL)] = "Seven-point-two chapter: Song of Windblume"
    if version == "7.2.51":
        chs[str(TM_ADDED_BETA)] = "测试服独占秘闻"
        en[str(TM_ADDED_BETA)] = "Beta exclusive secret lore"
    is_prev, is_beta, is_51 = version == "7.1", version.startswith("7.2.5"), version == "7.2.51"
    p = "ART/UI/Readable"
    if is_beta and include_dialogue:
        for entry in (p_ for line in _BETA_RAW.splitlines() for p_ in line.split("||")):
            tid, cv, ev = entry.split("\t")
            chs[tid], en[tid] = cv, ev
        m_pre = ("测试改动前文本", "Beta pre-edit text")
        m_post = ("测试改动后文本", "Beta post-edit text")
        chs[str(TM_DL_BETA_MOD_REF)], en[str(TM_DL_BETA_MOD_REF)] = m_post if is_51 else m_pre
        if is_51:
            chs[str(TM_DL_WQ_1)] = "测试服修订：野外遗迹发现古老铭文。"
            en[str(TM_DL_WQ_1)] = "Beta revised: Ancient runes discovered in the ruins."
    loc: list[tuple[object, ...]] = [
        (50001, f"{p}/CHS/BookWind_CHS.txt", f"{p}/EN/BookWind_EN.txt"),
        (50002, f"{p}/CHS/WeaponSkyward_CHS.txt", f"{p}/EN/WeaponSkyward_EN.txt"),
        (50003, "CHS/Intro_CHS.mihoyobin", "EN/Intro_EN.mihoyobin"),
    ]
    doc: list[tuple[object, ...]] = [(60001, [50001], TM_DOC_EXCLUSIVE)]
    doc.append((60002, [50002], TM_DOC_WEAPON))
    if pad_for_schema_cli:
        for i in range(1, 105):
            chs[str(90000 + i)], en[str(90000 + i)] = f"典籍标题{i}", f"Archive Title {i}"
            loc.append((51000 + i, f"{p}/CHS/PadBook{i}_CHS.txt", f"{p}/EN/PadBook{i}_EN.txt"))
            doc.append((61000 + i, [51000 + i], 90000 + i))
    cust = [(1, TM_STABLE_RUBY, TM_STABLE_RUBY), (2, TM_SHARED_EXCEL, TM_MODIFIED)]
    cust.append((3, TM_HIGHLIGHT, TM_HIGHLIGHT))
    if is_beta and include_dialogue and is_51:
        cust.append((4, TM_ADDED_BETA, TM_ADDED_BETA))
    srt = f"1\n00:00:01,000 --> 00:00:0{3 if is_prev else 4},000\n"
    mtm = [("HERO_M", TM_MTM_HERO_M), ("HERO_F", TM_MTM_HERO_F)]
    w_r, r_r = [(11401, TM_WEAPON_NAME, 60002)], [(75510, TM_RELIQUARY_NAME, 60001)]
    c_r, f_r = [(200101, TM_COSTUME_NAME, 60001)], [(140001, TM_FLYCLOAK_NAME, 60001)]
    files: dict[str, str] = {
        "TextMap/TextMapCHS.json": j(chs),
        "TextMap/TextMapEN.json": j(en),
        sm.MANUAL_TEXTMAP_TABLE: rows("textMapId textMapContentTextMapHash", mtm),
        sm.LOCALIZATION_TABLE: rows("id scPath enPath", loc),
        sm.DOCUMENT_TABLE: rows("id contentLocalizedIds titleTextMapHash", doc),
        sm.WEAPON_TABLE: rows("id nameTextMapHash storyId", w_r),
        sm.RELIQUARY_TABLE: rows("id nameTextMapHash storyId", r_r),
        sm.AVATAR_COSTUME_TABLE: rows("skinId nameTextMapHash itemId", c_r),
        sm.AVATAR_FLYCLOAK_TABLE: rows("flycloakId nameTextMapHash materialId", f_r),
        "ExcelBinOutput/CustomItemExcelConfigData.json": rows("id nameTextMapHash obfHash", cust),
        "Subtitle/CHS/Intro_CHS.srt": f"{srt}风起字幕正文\n",
        "Subtitle/CHS/Intro_CHS.txt": "应被SRT覆盖的旧字幕",
        "Subtitle/EN/Intro_EN.srt": f"{srt}Windrise subtitle body\n",
    }
    if not is_beta:
        c2, e2 = ("旧词", "old") if is_prev else ("新词", "new")
        files["Readable/CHS/BookWind_CHS.txt"] = f"第一段风之诗。\n第二段{c2}。"
        files["Readable/EN/BookWind_EN.txt"] = f"First verse of wind.\nSecond {e2} line."
        files["Readable/CHS/WeaponSkyward_CHS.txt"] = "天空之刃曾守护高塔。"
        files["Readable/EN/WeaponSkyward_EN.txt"] = "Skyward Blade once guarded the spire."
    if not include_dialogue:
        return files

    def _dn(
        nid: int, ch: int, nxt: list[int] | None = None, role: str = str(NPC_AMBER), **kw: object
    ) -> dict[str, object]:
        g = kw.get
        rl = {"type": g("rt", "TALK_ROLE_NPC"), "id": role}
        d = row(_DN_C, (nid, nxt or [], rl, ch, g("rn", 0), g("sh", "TALK_SHOW_DEFAULT")))
        ex = {k: g(a) for a, k in (("tl", "talkTitleTextMapHash"), ("ic", "optionIcon")) if g(a)}
        return d | ex

    def _qbin(mq: int, tid: int, talks: list[object], dlist: list[object]) -> str:
        fc = [{"type": "QUEST_CONTENT_COMPLETE_TALK", "param": [tid, 0]}]
        sq_c = "subId order descTextMapHash stepDescTextMapHash finishCond"
        sq = row(sq_c, (mq * 100 + 1, 1, TM_SQ_DESC, TM_SQ_STEP, fc))
        return j({"id": mq, "subQuests": [sq], "talks": talks, "dialogList": dlist})

    def _qt(
        tid: int, init_d: int, nxt: list[int], sub: int | None, np: list[int] | None = None
    ) -> dict[str, object]:
        c = [] if sub is None else [{"type": "QUEST_COND_STATE_EQUAL", "param": [str(sub), "2"]}]
        k_q = "id initDialog nextTalks beginCondComb beginCond"
        return row(k_q, (tid, init_d, nxt, "LOGIC_AND", c)) | ({"npcId": np} if np else {})

    a, k, pm = NPC_AMBER, NPC_KAEYA, NPC_PAIMON
    anec = [
        (ANECDOTE_EXISTING_ID, a, [STORYBOARD_EXISTING_ID], TM_ANEC_OLD_TITLE, TM_ANEC_OLD_DESC)
    ]
    rem = [(9101, 9102, TM_SPEAKER_REMINDER, TM_DL_REM_1)]
    rem.append((9102, 0, TM_SPEAKER_REMINDER, TM_DL_REM_2))
    if not is_prev:
        anec.append((ANECDOTE_NEW_ID, k, [STORYBOARD_NEW_ID], TM_ANEC_NEW_TITLE, TM_ANEC_NEW_DESC))
        rem.append((9103, 0, TM_SPEAKER_REMINDER, TM_DL_REM_SOLO))
    nt, gt, q_b, q_e = (
        "MAINQUEST_TAG_NONE",
        "MAINQUEST_TAG_GUIDE",
        MQ_AQ_START * 100 + 1,
        MQ_AQ_END * 100 + 1,
    )
    s1, s2 = TM_MQ_AQ_START_TITLE, TM_MQ_AQ_START_DESC
    mq_r: list[tuple[object, ...]] = [
        (MQ_AQ_START, CHAPTER_ID, 1, "AQ", nt, ACTIVITY_ID, [MQ_AQ_END], s1, s2),
        (MQ_AQ_END, CHAPTER_ID, 1, "AQ", gt, 0, [], TM_MQ_AQ_END_TITLE, TM_MQ_AQ_END_DESC),
        (MQ_WQ_SOLO, 0, 0, "WQ", gt, 0, [], TM_MQ_WQ_TITLE, TM_MQ_WQ_DESC),
        (MQ_COOP, 0, 0, "LQ", nt, 0, [], TM_MQ_COOP_TITLE, TM_MQ_COOP_DESC),
    ]
    tk_r: list[tuple[object, ...]] = [
        (40001, MQ_AQ_START, 50001, "TALK_NORMAL_QUEST"),
        (40004, MQ_WQ_SOLO, 50041, "TALK_NORMAL_QUEST"),
        (40006, ACTIVITY_ID, 50061, "TALK_ACTIVITY"),
    ]
    npcs_r = [(a, TM_NPC_AMBER), (k, TM_NPC_KAEYA), (pm, TM_NPC_PAIMON)]
    if is_beta:
        npcs_r += [(NPC_BETA_ONLY, TM_NPC_BETA_ONLY), (NPC_BETA_META, TM_NPC_BETA_META)]
        b_sp = [
            (MQ_BETA_NEW, TM_MQ_BETA_NEW_TITLE, TM_MQ_BETA_NEW_DESC, 40101, 54001, NPC_BETA_ONLY)
        ]
        if is_51:
            r_t, r_d = TM_MQ_BETA_RED_TITLE, TM_MQ_BETA_RED_DESC
            b_sp.append((MQ_BETA_REDACTED, r_t, r_d, 40201, 54021, NPC_BETA_META))
        for mq, th, dh, tid, init_d, nid in b_sp:
            mq_r.append((mq, 0, 0, "WQ", nt, 0, [], th, dh))
            tk_r.append((tid, mq, init_d, "TALK_NORMAL_QUEST"))
            q_tl: list[object] = [_qt(tid, init_d, [], mq * 100 + 1, [nid])]
            files[f"BinOutput/Quest/{mq}.json"] = _qbin(mq, tid, q_tl, [])
    ch_c = "id beginQuestId endQuestId style groupId chapterTitleTextMapHash chapterNumTextMapHash"
    ch_r = [(CHAPTER_ID, q_b, q_e, "CHAPTER_STYLE_TYPE_AQ", CHAPTER_ID, TM_CH_TITLE, TM_CH_NUM)]
    qc_r = [(CHAPTER_ID * 10000 + 1, CHAPTER_ID, MQ_AQ_START, 1)]
    qc_r.append((CHAPTER_ID * 10000 + 2, CHAPTER_ID, MQ_AQ_END, 2))
    amq_r = [(ACTIVITY_ID, [MQ_AQ_START])]
    files |= {
        sm.NPC_TABLE: rows("id nameTextMapHash", npcs_r),
        sm.GADGET_TABLE: rows("id nameTextMapHash", [(GADGET_SIGN, TM_GADGET_SIGN)]),
        sm.NEW_ACTIVITY_TABLE: rows("activityId nameTextMapHash", [(ACTIVITY_ID, TM_ACT_NAME)]),
        sm.CHAPTER_TABLE: rows(ch_c, ch_r),
        sm.MAIN_QUEST_TABLE: rows(_MQ_COLS, mq_r),
        sm.NEW_ACTIVITY_MAIN_QUEST_TABLE: rows("activityType questIdList", amq_r),
        sm.ANECDOTE_TABLE: rows("id npcId storyboardIds titleTextMapHash descTextMapHash", anec),
        sm.REMINDER_TABLE: rows("id nextReminderId speakerTextMapHash contentTextMapHash", rem),
        sm.QUEST_CODEX_TABLE: rows("id chapterId parentQuestId sortOrder", qc_r),
        _TK_PATH: rows("id questId initDialog loadType", tk_r),
    }
    ic, tl, u, t = "UI_Icon_Intee_Talk", TM_TITLE_KNIGHT, TM_DL_UNLINKED, "BinOutput/Talk"
    sa, sk, sp, n5 = str(a), str(k), str(pm), [] if is_prev else [50005]
    pl, fs = "TALK_ROLE_PLAYER", "TALK_SHOW_FORCE_SELECT"
    aq = [
        _dn(50001, TM_DL_AQ_1, [50002], sa, rn=TM_OVERRIDE_MYSTERY, tl=tl, ic=ic),
        _dn(50002, TM_DL_AQ_2, [50003, 50004], sp),
        _dn(50003, TM_DL_AQ_CHOICE_A, n5, "", rt=pl, sh=fs, ic=ic),
        _dn(50004, TM_DL_AQ_CHOICE_B, n5, "", rt=pl),
    ]
    if not is_prev:
        aq.append(_dn(50005, TM_DL_AQ_NEW_LINE, role="", rt="TALK_ROLE_MATE_AVATAR"))
    unl = [_dn(50091, u, role=sk, rn=TM_NPC_KAEYA, tl=tl, ic=ic)]
    if pad_for_schema_cli:
        unl += [_dn(59000 + i, u, role=sa, rn=TM_NPC_AMBER, tl=tl, ic=ic) for i in range(16)]
    c1 = _dn(55001, TM_DL_COOP_1, [55002], sa, rn=TM_NPC_AMBER, ic=ic)
    gn = _dn(50051, TM_DL_GADGET_LINK, role=str(GADGET_SIGN), rt="TALK_ROLE_GADGET")
    q4, cf = _dn(50041, TM_DL_WQ_1, role=sk, rn=TM_NPC_KAEYA, tl=tl), f"Coop/{MQ_COOP * 100 + 1}_0"
    talks = [
        ("Quest/40001", 40001, "QUEST", aq),
        ("Quest/40003", 40003, "QUEST", [_dn(50031, TM_DL_AQ_2, role=sp)]),
        ("Quest/40004", 40004, "QUEST", [q4]),
        ("Gadget/40005", 40005, "GADGET", [gn]),
        ("Activity/40006", 40006, "ACTIVITY", [_dn(50061, TM_DL_ACT_1, role=sp)]),
        ("Storyboard/40007", 40007, "FREE", [_dn(50071, TM_DL_ANEC_OLD, role=sa)]),
        ("FreeGroup/40009", 40009, "FREE", unl),
        (cf, 45001, "COOP", [c1, _dn(55002, TM_DL_AQ_2, role=sp)]),
    ]
    if not is_prev:
        q2 = [_dn(50021, TM_DL_AQ_NEW_CONV, [50022], sa), _dn(50022, TM_SHARED_DIALOGUE, role=sa)]
        s8 = [_dn(50081, TM_DL_ANEC_NEW, role=sk)]
        talks += [("Quest/40002", 40002, "QUEST", q2), ("Storyboard/40008", 40008, "FREE", s8)]
    if is_beta:
        bn = [_dn(54001, TM_DL_BETA_MOD_REF, [54002] if is_51 else [], str(NPC_BETA_ONLY))]
        if is_51:
            bn.append(_dn(54002, TM_ADDED_BETA, role=str(NPC_BETA_ONLY)))
            rn_b = [_dn(54021, TM_DL_BETA_REDACTED_HASH, role=sp)]
            talks.append(("Quest/40201", 40201, "QUEST", rn_b))
        talks.append(("Quest/40101", 40101, "QUEST", bn))
    for sub, tid, tt, ns in talks:
        files[f"{t}/{sub}.json"] = j({"talkId": tid, "type": tt, "dialogList": ns})
    gd = [_dn(60001, TM_DL_GLOBAL_1, [60002], sp), _dn(60002, TM_DL_GLOBAL_2, role=sa)]
    sbs = [(STORYBOARD_EXISTING_ID, 40007, 50071, a)]
    if not is_prev:
        gd.append(_dn(60003, TM_DL_GLOBAL_SOLO, role=sk))
        sbs.append((STORYBOARD_NEW_ID, 40008, 50081, k))
    files[sm.GLOBAL_DIALOG_PATH] = j({"dialogList": gd})
    e1 = _dn(51001, TM_DL_QUEST_EMBED, [51002], sp, rn=TM_NPC_PAIMON, tl=tl, ic=ic)
    q1_t: list[object] = [_qt(40001, 50001, [40003], q_b), _qt(40003, 50031, [], None)]
    q2_t: list[object] = [] if is_prev else [_qt(40002, 50021, [], q_e)]
    q1_d: list[object] = [e1, _dn(51002, TM_DL_AQ_2, role=sa)]
    files[f"BinOutput/Quest/{MQ_AQ_START}.json"] = _qbin(MQ_AQ_START, 40001, q1_t, q1_d)
    files[f"BinOutput/Quest/{MQ_AQ_END}.json"] = _qbin(MQ_AQ_END, 40002, q2_t, [])
    ag = {"activityId": ACTIVITY_ID, "talks": [{"id": 40006, "initDialog": 50061}]}
    gg = {"talks": [{"id": 40005, "questId": MQ_WQ_SOLO, "initDialog": 50051}]}
    files[f"{t}/ActivityGroup/{ACTIVITY_ID}.json"], files[f"{t}/GadgetGroup/1.json"] = j(ag), j(gg)
    for gid, tid, init_d, npc_id in sbs:
        tr_ = [{"id": tid, "questId": gid, "initDialog": init_d, "npcId": [npc_id]}]
        files[f"{t}/StoryboardGroup/{gid}.json"] = j({"groupId": gid, "talks": tr_})
    c_k = "itemId itemType nextItemId dialogs"
    c1_d = [{"soundId": 50001, "text": {"textId": TM_DL_AQ_1}}]
    c2_d = [{"soundId": 50002, "text": {"textId": TM_DL_AQ_2}}]
    v_it = {"itemId": 3, "itemType": "Video", "cutsceneIndex": q_b}
    c_it = [row(c_k, (1, "SingleDialog", 2, c1_d)), row(c_k, (2, "SingleDialog", 3, c2_d)), v_it]
    subq = [{"subQuestTitle": {"textId": TM_SQ_DESC}, "items": c_it}]
    vc = {"damageRatio": "VIDEO", "videoConfig": {"videoName": "Intro.usm", "subtitleId": 50003}}
    files[f"BinOutput/CodexQuest/{MQ_AQ_START}.json"] = j(
        {"mainQuestId": MQ_AQ_START, "subQuests": subq}
    )
    files[f"BinOutput/Cutscene/{q_b}.json"] = j({"normal": vc})
    return files


@dataclass(frozen=True)
class SyntheticWorkspace:
    root: Path
    cbt3_dir: Path
    rel_repo: Path
    beta_primary_repo: Path
    beta_readable_repo: Path
    registry_path: Path
    substitutions_path: Path
    schemas_dir: Path
    sources_path: Path
    sources_rel_only_path: Path
    rel_shas: dict[str, str]
    beta_primary_shas: dict[str, str]
    beta_readable_shas: dict[str, str]


def build_synthetic_workspace(
    root: Path,
    *,
    pad_for_schema_cli: bool = False,
    rel_dialogue: bool = True,
    beta_dialogue: bool = False,
) -> SyntheticWorkspace:
    repos, cbt3 = root / "repos", root / "repos/cbt3"
    write_json(cbt3 / "TextMap/TextMapCHS.json", {str(TM_STABLE_RUBY): _STABLE_CHS})
    write_json(cbt3 / "TextMap/TextMapEN.json", {str(TM_STABLE_RUBY): _STABLE_EN})
    for loc, txt in (
        ("CHS/BookOld_CHS.txt", "三测旧书正文"),
        ("EN/BookOld_EN.txt", "CBT3 old book"),
    ):
        (fp := cbt3 / "Readable" / loc).parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(txt, encoding="utf-8")

    def _mk(name: str, pfx: str, vs: tuple[str, ...], dlg: bool) -> tuple[Path, dict[str, str]]:
        r, pad = repos / name, pad_for_schema_cli
        cs = [
            (f"{pfx} {v}", build_snapshot_files(v, include_dialogue=dlg, pad_for_schema_cli=pad))
            for v in vs
        ]
        return r, dict(zip(vs, make_git_repo(r, cs), strict=True))

    rel_r, rel_s = _mk("rel-current", "REL", ("7.1", "7.2"), rel_dialogue)
    beta_r, beta_s = _mk("beta-primary", "BETA", ("7.2.50", "7.2.51"), beta_dialogue)
    br_r = repos / "beta-readable"
    br_f = {
        "CHS/风之测试书 [BetaBook_CHS].txt": "<!-- LANG:CHS -->\n测试服风之书内容",
        "EN/Beta Wind Book [BetaBook_EN].txt": "<!-- LANG:EN -->\nBeta wind book body",
    }
    br_s = {"7.2.50": make_git_repo(br_r, [("BETA readable 7.2.50", br_f)])[0]}
    cfg, sdir = root / "config", root / "config/schemas"
    sdir.mkdir(parents=True, exist_ok=True)
    reg_d = {
        "cbt3": {"kind": "directory", "channel": "REL", "version": "0.9"},
        "rel-current": {"kind": "git", "channel": "REL", "commits": rel_s},
        "beta-primary": {"kind": "git", "channel": "BETA", "commits": beta_s},
        "beta-readable": {"kind": "git", "channel": "BETA", "commits": br_s},
    }
    reg = write_json(cfg / "registry.json", reg_d)
    subs = write_json(cfg / "substitutions.json", default_substitutions_dict())
    ov = {
        sm.CHAPTER_TABLE: {"groupId": "groupId"},
        sm.BINOUTPUT_CODEX_QUEST_GROUP: {"subQuests.items.cutsceneIndex": "cutsceneIndex"},
        sm.BINOUTPUT_QUEST_GROUP: {"talks.npcId": "npcId"},
    }
    for v, dlg in (("7.1", rel_dialogue), ("7.2", rel_dialogue), ("7.2.5x", beta_dialogue)):
        fm = canonical_field_mapping(v, include_dialogue=dlg, overrides=ov if dlg else None)
        save_field_mapping(fm, sdir / f"field_mappings_{v}.json")
    ro = {"cbt3": str(cbt3), "rel-current": str(rel_r)}
    all_s = {**ro, "beta-primary": str(beta_r), "beta-readable": str(br_r)}
    src = write_json(root / "sources.json", all_s)
    src_ro = write_json(root / "sources_rel_only.json", ro)
    return SyntheticWorkspace(
        root, cbt3, rel_r, beta_r, br_r, reg, subs, sdir, src, src_ro, rel_s, beta_s, br_s
    )


def load_synthetic_workspace(root: Path) -> SyntheticWorkspace:
    repos, cfg, reg = root / "repos", root / "config", root / "config/registry.json"
    reg_d = msgspec.json.decode(reg.read_bytes(), type=dict[str, dict[str, object]])

    def _c(sid: str) -> dict[str, str]:
        raw = reg_d[sid]["commits"]
        assert isinstance(raw, dict)
        return {str(k): str(v) for k, v in raw.items()}

    p = (repos / "cbt3", repos / "rel-current", repos / "beta-primary", repos / "beta-readable")
    c = (reg, cfg / "substitutions.json", cfg / "schemas", root / "sources.json")
    s_ro = root / "sources_rel_only.json"
    return SyntheticWorkspace(
        root, *p, *c, s_ro, _c("rel-current"), _c("beta-primary"), _c("beta-readable")
    )


def shared_compiled_bundle(
    tmp_path_factory: pytest.TempPathFactory, name: str, ws: SyntheticWorkspace, *, rel_only: bool
) -> tuple[Path, bm.Manifest]:
    def _b(d: Path) -> bm.Manifest:
        return compile_synthetic_bundle(ws, d / "dist", rel_only=rel_only)

    bdir = shared_fixture_dir(tmp_path_factory, name, _b) / "dist"
    return bdir, read_manifest_with_sha256(bdir)[0]


def compile_synthetic_bundle(
    ws: SyntheticWorkspace, out_dir: Path, *, rel_only: bool = False, pack_path: Path | None = None
) -> bm.Manifest:
    src = ws.sources_rel_only_path if rel_only else ws.sources_path
    return pb_mod.build_bundle(
        out_dir=out_dir,
        sources_path=src,
        registry_path=ws.registry_path,
        substitutions_path=ws.substitutions_path,
        schemas_dir=ws.schemas_dir,
        pack_path=pack_path,
        heap_size=15_000_000,
        num_threads=1,
    )


class MemoryReader:
    def __init__(self, files: Mapping[str, object]) -> None:
        self._blobs = {
            normalize_rel_path(k): v
            if isinstance(v, bytes)
            else (v if isinstance(v, str) else j(v)).encode()
            for k, v in files.items()
        }
        self._sorted_keys: tuple[str, ...] = tuple(sorted(self._blobs))

    def list_files(self, prefix: str | None = None) -> tuple[str, ...]:
        return filter_files_by_prefix(self._sorted_keys, prefix)

    def has_file(self, path: str) -> bool:
        return normalize_rel_path(path) in self._blobs

    def read_bytes(self, path: str) -> bytes:
        if (norm := normalize_rel_path(path)) not in self._blobs:
            raise FileNotFoundError(norm)
        return self._blobs[norm]

    def close(self) -> None:
        return None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def vers(*specs: VersionSpec) -> list[bm.VersionRow]:
    out: list[bm.VersionRow] = []
    for i, s in enumerate(specs):
        lbl, rd, sub = (
            (s, False, False) if isinstance(s, str) else (*s, False) if len(s) == 2 else s
        )
        ch = "BETA" if lbl.count(".") >= 2 else "REL"
        r = row(_K_VER, (i, encode_version(lbl), lbl, ch, True, rd, sub))
        out.append(msgspec.convert(r, bm.VersionRow))
    return out


def dt(
    did: int, text: str, loc: Loc = "CHS", src: Src = "TextMap", ver: int = V72, **kw: object
) -> bm.DistinctTextRow:
    rel, beta, hr = bool(kw.pop("rel", True)), bool(kw.pop("beta", False)), kw.pop("hr", None)
    mask_raw, seq_raw = kw.pop("mask", None), kw.pop("seq", None)
    mask_v = int(mask_raw) if isinstance(mask_raw, int) else 0
    seq_v = (
        int(seq_raw)
        if isinstance(seq_raw, int)
        else (bm.mask_first_seen_seq(mask_v) if mask_v > 0 else 0)
    )
    vals = (did, loc, src, text, mask_v, seq_v, rel, beta, (rel or not beta) if hr is None else hr)
    out = msgspec.convert(row(_K_DT, vals) | kw, bm.DistinctTextRow)
    if mask_raw is None:
        if len(_legacy_dt_specs) > 20_000:
            _legacy_dt_specs.clear()
        _legacy_dt_specs[id(out)] = (ver, int(seq_raw) if isinstance(seq_raw, int) else None)
    else:
        _legacy_dt_specs.pop(id(out), None)
    return out


def tr(
    did: int, key: str, loc: Loc = "CHS", src: Src = "TextMap", ver: int = V72, **kw: object
) -> bm.TextRecordRow:
    rel, beta = bool(kw.pop("rel", True)), bool(kw.pop("beta", False))
    sp_raw, sa_raw, hr = kw.pop("spans", None), kw.pop("sa", None), kw.pop("hr", None)
    mask_raw, seq_raw = kw.pop("mask", None), kw.pop("seq", None)
    mask_v = int(mask_raw) if isinstance(mask_raw, int) else 0
    seq_v = (
        int(seq_raw)
        if isinstance(seq_raw, int)
        else (bm.mask_first_seen_seq(mask_v) if mask_v > 0 else 0)
    )
    hr_v = (rel or not beta) if hr is None else hr
    vals = (did, loc, src, key, mask_v, seq_v, rel, beta, hr_v)
    out = msgspec.convert(row(_K_TR, vals) | kw, bm.TextRecordRow)
    if mask_raw is None:
        if len(_legacy_tr_specs) > 20_000:
            _legacy_tr_specs.clear()
        sp_s = None if sp_raw is None else str(sp_raw)
        sa_s = None if sa_raw is None else str(sa_raw)
        _legacy_tr_specs[id(out)] = (
            ver,
            int(seq_raw) if isinstance(seq_raw, int) else None,
            sp_s,
            sa_s,
        )
    else:
        _legacy_tr_specs.pop(id(out), None)
    return out


def _parse_span_expr(
    expr: str, label_to_seq: Mapping[str, int], present_seqs: Sequence[int]
) -> int:
    mask = 0
    for part in expr.split(","):
        tok = part.strip()
        if not tok:
            continue
        if "-" in tok:
            a, _, b = tok.partition("-")
            sa, sb = label_to_seq.get(a.strip()), label_to_seq.get(b.strip())
            if sa is not None and sb is not None:
                for si in present_seqs:
                    if sa <= si <= sb:
                        mask |= 1 << si
        elif (si := label_to_seq.get(tok)) is not None:
            mask |= 1 << si
    return mask


def _resolve_pipeline_rows(
    versions: Sequence[bm.VersionRow],
    distinct_texts: DtList,
    text_records: TrList,
    excel_files: list[bm.ExcelFileRow],
) -> tuple[DtList, TrList, list[bm.ExcelFileRow]]:
    if not versions:
        return distinct_texts, text_records, excel_files
    code_to_seq = {v.code: v.seq_idx for v in versions}
    label_to_seq = {v.label: v.seq_idx for v in versions}
    all_seqs = [v.seq_idx for v in versions]
    rel_seqs = [v.seq_idx for v in versions if v.channel == "REL"]
    rel_mask = sum(1 << s for s in rel_seqs)
    has_beta = any(v.channel == "BETA" for v in versions)
    src_attrs: tuple[tuple[Src, str], ...] = (
        ("TextMap", "has_textmap"),
        ("Readable", "has_readable"),
        ("Subtitle", "has_subtitle"),
    )
    rel_bit: dict[Src, int] = {}
    beta_bit: dict[Src, int] = {}
    pres_all: dict[Src, list[int]] = {}
    for src, attr in src_attrs:
        ai = [v.seq_idx for v in versions if getattr(v, attr)] or all_seqs
        ri = [v.seq_idx for v in versions if v.channel == "REL" and getattr(v, attr)] or rel_seqs
        bi = [v.seq_idx for v in versions if v.channel == "BETA" and getattr(v, attr)]
        rb = (1 << ri[-1]) if ri else 0
        bb = ((1 << bi[-1]) if bi else rb) if has_beta else 0
        rel_bit[src], beta_bit[src], pres_all[src] = rb, bb, ai

    res_trs: TrList = []
    rec_mask_by_doc: dict[int, int] = {}
    for r in text_records:
        if r.version_mask > 0:
            res_trs.append(r)
            rec_mask_by_doc[r.doc_id] = rec_mask_by_doc.get(r.doc_id, 0) | r.version_mask
            continue
        spec = _legacy_tr_specs.get(id(r))
        ver_code, exp_seq, sp_rel, sp_all = spec if spec is not None else (0, None, None, None)
        pseqs = pres_all[r.text_source]
        mask = 0
        if sp_all is not None:
            mask = _parse_span_expr(sp_all, label_to_seq, pseqs)
        elif sp_rel is not None:
            mask = _parse_span_expr(sp_rel, label_to_seq, pseqs)
        if mask == 0 and (vs := code_to_seq.get(ver_code)) is not None:
            mask = 1 << vs
        if sp_all is None:
            rb, bb = rel_bit[r.text_source], beta_bit[r.text_source]
            if r.in_latest_rel and rb:
                mask |= rb
            elif not r.in_latest_rel and rb:
                mask &= ~rb
            if r.in_latest_beta and bb:
                mask |= bb
            elif not r.in_latest_beta and bb and (bb != rb or not r.in_latest_rel):
                mask &= ~bb
            if not r.has_rel:
                mask &= ~rel_mask
        if (vs := code_to_seq.get(ver_code)) is not None and mask == 0:
            mask = 1 << vs
        if mask == 0:
            mask = 1 << versions[0].seq_idx
        fs_seq = (
            exp_seq
            if exp_seq is not None
            else (
                code_to_seq[ver_code]
                if ver_code in code_to_seq and ((mask >> code_to_seq[ver_code]) & 1)
                else bm.mask_first_seen_seq(mask)
            )
        )
        nr = msgspec.structs.replace(r, version_mask=mask, pair_first_seen_seq=fs_seq)
        res_trs.append(nr)
        rec_mask_by_doc[r.doc_id] = rec_mask_by_doc.get(r.doc_id, 0) | mask

    res_dts: DtList = []
    for d in distinct_texts:
        if d.version_mask > 0:
            res_dts.append(d)
            continue
        spec_d = _legacy_dt_specs.get(id(d))
        ver_code, exp_seq = spec_d if spec_d is not None else (0, None)
        mask = rec_mask_by_doc.get(d.doc_id, 0)
        if (vs := code_to_seq.get(ver_code)) is not None:
            mask |= 1 << vs
        rb, bb = rel_bit[d.text_source], beta_bit[d.text_source]
        if d.in_latest_rel and rb:
            mask |= rb
        elif not d.in_latest_rel and rb:
            mask &= ~rb
        if d.in_latest_beta and bb:
            mask |= bb
        elif not d.in_latest_beta and bb and (bb != rb or not d.in_latest_rel):
            mask &= ~bb
        if not d.has_rel:
            mask &= ~rel_mask
        if mask == 0:
            mask = 1 << (code_to_seq.get(ver_code, versions[0].seq_idx))
        fs_seq = (
            exp_seq
            if exp_seq is not None
            else (
                code_to_seq[ver_code]
                if ver_code in code_to_seq and ((mask >> code_to_seq[ver_code]) & 1)
                else bm.mask_first_seen_seq(mask)
            )
        )
        res_dts.append(msgspec.structs.replace(d, version_mask=mask, value_first_seen_seq=fs_seq))

    res_efs: list[bm.ExcelFileRow] = []
    for ef in excel_files:
        if ef.version_mask > 0:
            res_efs.append(ef)
            continue
        em = (rel_bit["TextMap"] if ef.in_rel else 0) | (beta_bit["TextMap"] if ef.in_beta else 0)
        if em == 0:
            em = 1 << versions[0].seq_idx
        res_efs.append(msgspec.structs.replace(ef, version_mask=em))
    return res_dts, res_trs, res_efs


def cl(key: str, new_id: int, old_id: int | None = None, **kw: object) -> bm.ChangelogEntryRow:
    ck = "added" if old_id is None else "modified"
    c, lo, sr = kw.pop("ch", "REL"), kw.pop("loc", "CHS"), kw.pop("src", "TextMap")
    r = row(_K_CL, (c, lo, sr, key, ck, old_id, new_id))
    return msgspec.convert(r | kw, bm.ChangelogEntryRow)


def xref(key: str, fn: str, **kw: object) -> bm.ExcelRefRow:
    p = kw.pop
    a = (key, fn, p("rel", True), p("beta", False))
    b = (p("line", 0), p("cnt", 0), p("b_line", 0), p("b_cnt", 0))
    return msgspec.convert(row(_K_XR, (*a, *b)) | kw, bm.ExcelRefRow)


def make_text_pipeline_result(
    *,
    versions: list[bm.VersionRow],
    distinct_texts: DtList,
    text_records: TrList,
    latest_rel_code: int | None,
    **kw: object,
) -> TextPipelineResult:
    raw_refs, raw_files = kw.pop("excel_refs", None), kw.pop("excel_files", None)
    refs = list(raw_refs) if isinstance(raw_refs, list) else []
    if isinstance(raw_files, list):
        files: list[bm.ExcelFileRow] = list(raw_files)
    else:
        fl: dict[str, list[bool]] = {}
        for ref in refs:
            g = fl.setdefault(ref.filename, [False, False])
            g[0], g[1] = g[0] or bool(ref.in_rel), g[1] or bool(ref.in_beta)
        ef = bm.ExcelFileRow
        files = [
            ef(file_id=i, filename=n, in_rel=g[0], in_beta=g[1])
            for i, (n, g) in enumerate(sorted(fl.items()), 1)
        ]
    distinct_texts, text_records, files = _resolve_pipeline_rows(
        versions, distinct_texts, text_records, files
    )
    has_beta = any(v.channel == "BETA" for v in versions)
    er: dict[Src, int | None] = {}
    eb: dict[Src, int | None] = {}
    for src, attr in (
        ("TextMap", "has_textmap"),
        ("Readable", "has_readable"),
        ("Subtitle", "has_subtitle"),
    ):
        rc = next(
            (v.code for v in reversed(versions) if v.channel == "REL" and getattr(v, attr)), None
        )
        bc = (
            next(
                (v.code for v in reversed(versions) if v.channel == "BETA" and getattr(v, attr)),
                rc,
            )
            if has_beta
            else None
        )
        er[src], eb[src] = rc, bc
    lb = kw.get("latest_beta_code")
    a = (versions, distinct_texts, text_records, [], files, refs, [])
    b_ = (latest_rel_code, None, lb, None, er, eb)
    drop = {"readable_titles", "changelog_entries", "excel_file_contents", "excel_diffs"}
    clean = {k_: v_ for k_, v_ in kw.items() if v_ is not None or k_ not in drop}
    return msgspec.convert(row(_K_PR, (*a, *b_)) | clean, TextPipelineResult)


def quick_bundle(
    out_dir: Path,
    ver_specs: Sequence[VersionSpec],
    dts: DtList,
    trs: TrList,
    *,
    dlg: DlgIn = None,
    **kw: object,
) -> Path:
    vs = vers(*ver_specs)
    if any(r.text_source == "Readable" for r in dts) and not any(v.has_readable for v in vs):
        vs = [msgspec.structs.replace(v, has_readable=True) for v in vs]
    if any(r.text_source == "Subtitle" for r in dts) and not any(v.has_subtitle for v in vs):
        vs = [msgspec.structs.replace(v, has_subtitle=True) for v in vs]
    rels = [v.code for v in vs if v.channel == "REL"]
    betas = [v.code for v in vs if v.channel == "BETA"]
    pr = rels[-2] if len(rels) >= 2 else None
    lb, pb = (betas[-1], rels[-1]) if betas else (None, None)
    ex: dict[str, object] = {
        "previous_rel_code": pr,
        "latest_beta_code": lb,
        "previous_beta_base_code": pb,
    }
    ex |= {_QB_MAP.get(k, k): v for k, v in kw.items()}
    res = make_text_pipeline_result(
        versions=vs, distinct_texts=dts, text_records=trs, latest_rel_code=rels[-1], **ex
    )
    pb_mod.build_bundle_from_pipeline_result(
        res, out_dir, dialogue=dlg, heap_size=15_000_000, num_threads=1
    )
    return out_dir


def build_dialogue_test_bundle(
    raw: dm.RawDialogueSnapshot,
    *,
    tm_chs: StrMap,
    tm_en: StrMap,
    text_keys: Sequence[str],
    out_dir: Path,
    version_code: int = 70200,
    version_label: str = "7.2",
    previous_baseline: dm.DialogueBaselineSnapshot | None = None,
) -> Path:
    dts, trs = list[bm.DistinctTextRow](), list[bm.TextRecordRow]()
    ids_chs, ids_en, nid = dict[str, int](), dict[str, int](), 1
    for loc, tm, id_map in (("CHS", tm_chs, ids_chs), ("EN", tm_en, ids_en)):
        for tk in text_keys:
            if tk in tm:
                id_map[tk] = nid
                dts.append(dt(nid, tm[tk], loc, ver=version_code))
                trs.append(tr(nid, tk, loc, ver=version_code, spans=version_label))
                nid += 1
    subs = default_substitutions()
    built = da.build_dialogue_snapshot(
        raw, ids_chs, ids_en, None, None, tm_chs, tm_en, None, None, subs, previous_baseline
    )
    return quick_bundle(out_dir, (version_label,), dts, trs, dlg=built)
