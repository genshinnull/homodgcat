from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Self

import msgspec
import pytest
from filelock import FileLock

from homodgcat.bundle import models as bm
from homodgcat.bundle.manifest import read_manifest_with_sha256
from homodgcat.config import models as cm
from homodgcat.dialogue.assembler import build_dialogue_snapshot
from homodgcat.dialogue.models import DialogueBaselineSnapshot, RawDialogueSnapshot
from homodgcat.pipeline.builder import build_bundle, build_bundle_from_pipeline_result
from homodgcat.schemas import models as sm
from homodgcat.schemas.loader import save_field_mapping
from homodgcat.sources.base import filter_files_by_prefix, normalize_rel_path
from homodgcat.text.models import TextPipelineResult

TM_STABLE_RUBY, TM_MODIFIED, TM_ADDED_REL, TM_ADDED_BETA = 100_001, 100_002, 100_003, 100_004
TM_SHARED_EXCEL, TM_SHARED_DIALOGUE, TM_WHITESPACE = 100_005, 100_006, 100_007
TM_RICH_NORMALIZE, TM_HIGHLIGHT, TM_MTM_HERO_M, TM_MTM_HERO_F = 100_008, 100_009, 101_101, 101_102
TM_DOC_EXCLUSIVE, TM_DOC_WEAPON, TM_WEAPON_NAME = 101_110, 101_111, 101_112
TM_RELIQUARY_NAME, TM_COSTUME_NAME, TM_FLYCLOAK_NAME = 101_113, 101_114, 101_115
NPC_AMBER, NPC_KAEYA, NPC_PAIMON, GADGET_SIGN = 2001, 2002, 2003, 3001
NPC_BETA_ONLY, NPC_BETA_META = 2004, 2005
TM_NPC_AMBER, TM_NPC_KAEYA, TM_NPC_PAIMON, TM_GADGET_SIGN = 101_201, 101_202, 101_203, 101_204
TM_NPC_BETA_ONLY, TM_NPC_BETA_META = 101_208, 101_209
TM_OVERRIDE_MYSTERY, TM_TITLE_KNIGHT, TM_SPEAKER_REMINDER = 101_205, 101_206, 101_207
CHAPTER_ID, MQ_AQ_START, MQ_AQ_END, MQ_WQ_SOLO, MQ_COOP = 1001, 101, 102, 201, 301
MQ_BETA_NEW, MQ_BETA_REDACTED = 401, 402
ACTIVITY_ID, ANECDOTE_EXISTING_ID, ANECDOTE_NEW_ID = 5001, 7001, 7002
STORYBOARD_EXISTING_ID, STORYBOARD_NEW_ID = 8001, 8002
TM_DL_AQ_1, TM_DL_AQ_2, TM_DL_AQ_CHOICE_A, TM_DL_AQ_CHOICE_B = 101_401, 101_402, 101_403, 101_404
TM_DL_AQ_NEW_LINE, TM_DL_AQ_NEW_CONV, TM_DL_QUEST_EMBED = 101_405, 101_406, 101_407
TM_DL_WQ_1, TM_DL_COOP_1, TM_DL_ACT_1, TM_DL_ANEC_OLD = 101_408, 101_409, 101_410, 101_411
TM_DL_ANEC_NEW, TM_DL_UNLINKED, TM_DL_GLOBAL_1, TM_DL_GLOBAL_2 = 101_412, 101_413, 101_414, 101_415
TM_DL_GLOBAL_SOLO, TM_DL_REM_1, TM_DL_REM_2, TM_DL_REM_SOLO = 101_416, 101_417, 101_418, 101_419
TM_DL_GADGET_LINK, TM_CH_TITLE, TM_CH_NUM, TM_SQ_DESC = 101_420, 101_301, 101_302, 101_311
TM_DL_BETA_MOD_REF, TM_DL_BETA_REDACTED_HASH = 101_421, 999_991
TM_SQ_STEP, TM_ACT_NAME, TM_MQ_WQ_TITLE = 101_312, 101_313, 101_307
TM_MQ_AQ_START_TITLE, TM_MQ_AQ_START_DESC, TM_MQ_WQ_DESC = 101_303, 101_304, 101_308
TM_MQ_AQ_END_TITLE, TM_MQ_AQ_END_DESC, TM_MQ_COOP_TITLE = 101_305, 101_306, 101_309
TM_MQ_COOP_DESC, TM_ANEC_OLD_TITLE, TM_ANEC_OLD_DESC = 101_310, 101_314, 101_315
TM_ANEC_NEW_TITLE, TM_ANEC_NEW_DESC = 101_316, 101_317
TM_MQ_BETA_NEW_TITLE, TM_MQ_BETA_NEW_DESC = 101_318, 101_319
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
{TM_STABLE_RUBY}\t{_STABLE_CHS}\t{_STABLE_EN}
{TM_SHARED_EXCEL}\t星海共鸣\tStarlight Resonance
{TM_SHARED_DIALOGUE}\t星海共鸣\tStarlight Resonance
{TM_HIGHLIGHT}\t咖啡与<i>荧</i>的晨光\tCaf\u0065\u0301 and <i>Lumine</i> running dawn
{TM_MTM_HERO_M}\t哥哥\tBrother
{TM_MTM_HERO_F}\t妹妹\tSister
{TM_DOC_EXCLUSIVE}\t风之史诗\tChronicle of Wind
{TM_DOC_WEAPON}\t武器典籍\tArmory Compendium
{TM_WEAPON_NAME}\t天空之刃\tSkyward Blade
{TM_RELIQUARY_NAME}\t翠绿之影\tViridescent Venerer
{TM_COSTUME_NAME}\t海风之梦\tSea Breeze Dandelion
{TM_FLYCLOAK_NAME}\t初始之翼\tWings of First Flight
{TM_NPC_AMBER}\t安柏\tAmber
{TM_NPC_KAEYA}\t凯亚\tKaeya
{TM_NPC_PAIMON}\t派蒙\tPaimon
{TM_GADGET_SIGN}\t木质路牌\tWooden Signpost
{TM_OVERRIDE_MYSTERY}\t神秘骑手\tMysterious Outrider
{TM_TITLE_KNIGHT}\t侦察骑士\tOutrider
{TM_SPEAKER_REMINDER}\t吟游诗人\tBard
{TM_CH_TITLE}\t捕风的异乡人\tThe Outlander Who Caught the Wind
{TM_CH_NUM}\t序章 第一幕\tPrologue: Act I
{TM_MQ_AQ_START_TITLE}\t风起鹤归\tWindborne Arrival
{TM_MQ_AQ_START_DESC}\t踏上蒙德城外的微风之路，寻找失散的亲人。\t\
Walk the breezy road outside Mondstadt to find your twin.
{TM_MQ_AQ_END_TITLE}\t龙灾落幕\tStormterror Calmed
{TM_MQ_AQ_END_DESC}\t平息风魔龙之乱并见证西风骑士团的誓言。\t\
Settle the dragon crisis and witness the Knights' vow.
{TM_MQ_WQ_TITLE}\t荒野委托\tWilderness Commission
{TM_MQ_WQ_DESC}\t调查野外遗迹中的异常风元素波动。\t\
Investigate unusual Anemo fluctuations near ancient ruins.
{TM_MQ_COOP_TITLE}\t安柏的邀约\tAmber's Hangout
{TM_MQ_COOP_DESC}\t与安柏一同巡逻风起地并练习滑翔。\t\
Patrol Windrise with Amber and practice gliding.
{TM_SQ_DESC}\t与安柏交谈\tTalk to Amber
{TM_SQ_STEP}\t前往城门广场\tHead to the city gate
{TM_ACT_NAME}\t风花节庆典\tWindblume Festival
{TM_ANEC_OLD_TITLE}\t城门轶事\tGate Anecdote
{TM_ANEC_OLD_DESC}\t骑士团成员在清晨城门前记录下的一段温暖日常趣闻。\t\
A warm everyday tale recorded at the morning city gate by knights.
{TM_ANEC_NEW_TITLE}\t酒馆夜话\tTavern Night Tale
{TM_ANEC_NEW_DESC}\t夜幕降临后在天使的馈赠酒馆里听到的全新传说故事。\t\
A brand-new legend overheard at Angel's Share tavern after dusk.
{TM_DL_AQ_1}\t欢迎来到蒙德城，{{NICKNAME}}！\tWelcome to Mondstadt, {{NICKNAME}}!
{TM_DL_AQ_2}\t前面的风声有些异样。\tThe wind ahead sounds strange.
{TM_DL_AQ_CHOICE_A}\t我们一起去调查吧。\tLet us investigate together.
{TM_DL_AQ_CHOICE_B}\t先回城汇报情况。\tReport back to headquarters first.
{TM_DL_AQ_NEW_LINE}\t这是七点二新增的对话行。\tThis line was added in seven point two.
{TM_DL_AQ_NEW_CONV}\t这是七点二新增的完整会话。\t\
This entire conversation was added in seven point two.
{TM_DL_QUEST_EMBED}\t任务内嵌对话节点。\tEmbedded quest dialog node.
{TM_DL_WQ_1}\t野外遗迹发现古老铭文。\tAncient runes discovered in the ruins.
{TM_DL_COOP_1}\t今天的风向很适合滑翔！\tToday's wind is perfect for gliding!
{TM_DL_ACT_1}\t祝大家风花节快乐！\tHappy Windblume Festival everyone!
{TM_DL_ANEC_OLD}\t早安，今天巡逻一切正常。\tGood morning, patrol is clear.
{TM_DL_ANEC_NEW}\t今晚的蒲公英酒格外香醇。\tTonight's dandelion wine smells wonderful.
{TM_DL_UNLINKED}\t路边闲聊：听说果酒湖很美。\tStreet chatter: Cider Lake looks calm.
{TM_DL_GLOBAL_1}\t全局对话第一句。\tGlobal dialog line one.
{TM_DL_GLOBAL_2}\t全局对话第二句。\tGlobal dialog line two.
{TM_DL_GLOBAL_SOLO}\t单行全局语音。\tSolo global voice line.
{TM_DL_REM_1}\t微风拂过草原。\tA gentle breeze crosses the meadow.
{TM_DL_REM_2}\t远方传来琴声。\tLyre music echoes from afar.
{TM_DL_REM_SOLO}\t独行提醒语音。\tStandalone reminder bark.
{TM_DL_GADGET_LINK}\t路牌上刻着蒙德城的方向。\tThe signpost points toward Mondstadt."""
_GIT_CFG = [
    *("-c", "user.name=Test", "-c", "user.email=test@example.com"),
    *("-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", "-c", "core.hooksPath=/dev/null"),
]


def assert_raises(
    exc: type[BaseException] | tuple[type[BaseException], ...],
    fn: Callable[..., object],
    *args: object,
    match: str | None = None,
    **kwargs: object,
) -> BaseException:
    with pytest.raises(exc, match=match) as info:
        fn(*args, **kwargs)
    return info.value


def default_substitutions() -> cm.SubstitutionTable:
    entry = cm.SubstitutionEntry
    realnames = {
        "1": entry(chs="流浪者", en="Wanderer"),
        "2": entry(chs="小家伙", en="Little Guy"),
    }
    placeholders = cm.PlaceholderSubstitutions(
        nickname=entry(chs="旅行者", en="Traveler"), realnames=realnames
    )
    talk_roles = cm.TalkRoleSubstitutions(
        player=entry(chs="旅行者", en="Traveler"),
        mate_avatar=entry(chs="反主", en="Twin"),
    )
    return cm.SubstitutionTable(placeholders=placeholders, talk_roles=talk_roles)


def default_substitutions_dict() -> dict[str, object]:
    res = msgspec.to_builtins(default_substitutions())
    assert isinstance(res, dict)
    return {str(k): v for k, v in res.items()}


def write_json(path: Path, payload: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _j(payload: object) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _row(keys: str, vals: Sequence[object]) -> dict[str, object]:
    return dict(zip(keys.split(), vals, strict=True))


def _rows(keys: str, specs: Sequence[Sequence[object]]) -> str:
    cols = keys.split()
    return _j([dict(zip(cols, row, strict=True)) for row in specs])


def git_run(repo_dir: Path, *args: str) -> str:
    cmd = ["git", "-C", str(repo_dir), *_GIT_CFG, *args]
    return subprocess.run(
        cmd, check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout.strip()


def _quote_git_path(path: str) -> str:
    norm = normalize_rel_path(path)
    escaped = (
        norm.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def make_git_repo(
    repo_dir: Path, commits: Sequence[tuple[str, Mapping[str, str | bytes]]]
) -> list[str]:
    repo_dir.mkdir(parents=True, exist_ok=True)
    init = ["git", "init", "-q", "-b", "main", str(repo_dir)]
    subprocess.run(init, check=True, capture_output=True)
    if not commits:
        return []
    chunks: list[bytes] = []
    for idx, (msg, files) in enumerate(commits, start=1):
        msg_bytes = msg.encode("utf-8")
        ts = 1_700_000_000 + idx
        header = (
            f"commit refs/heads/main\nmark :{idx}\n"
            f"author Test <test@example.com> {ts} +0000\n"
            f"committer Test <test@example.com> {ts} +0000\n"
            f"data {len(msg_bytes)}\n"
        )
        chunks.append(header.encode("utf-8"))
        chunks.append(msg_bytes + b"\n")
        if idx > 1:
            chunks.append(f"from :{idx - 1}\ndeleteall\n".encode())
        for rel, body in files.items():
            raw = body if isinstance(body, bytes) else body.encode("utf-8")
            qpath = _quote_git_path(rel)
            chunks.append(f"M 100644 inline {qpath}\ndata {len(raw)}\n".encode())
            chunks.append(raw + b"\n")
    subprocess.run(
        ["git", "-C", str(repo_dir), "fast-import", "--quiet"],
        input=b"".join(chunks),
        check=True,
        capture_output=True,
    )
    out = git_run(repo_dir, "rev-list", "--reverse", "HEAD")
    return out.splitlines() if out else []


def _raise_if_failed(failed: Path, name: str) -> None:
    if failed.is_file():
        detail = failed.read_text(encoding="utf-8").strip()
        msg = f"Shared fixture {name!r} failed in another worker: {detail}"
        raise RuntimeError(msg)


def shared_fixture_dir(
    tmp_path_factory: pytest.TempPathFactory,
    name: str,
    builder: Callable[[Path], object],
) -> Path:
    base = tmp_path_factory.getbasetemp()
    shared_root = (base.parent if os.environ.get("PYTEST_XDIST_WORKER") else base) / "_shared"
    shared_root.mkdir(parents=True, exist_ok=True)
    target = shared_root / name
    ready = shared_root / f".{name}.ready"
    failed = shared_root / f".{name}.failed"
    if ready.is_file():
        return target
    _raise_if_failed(failed, name)
    with FileLock(str(shared_root / f".{name}.lock")):
        if ready.is_file():
            return target
        _raise_if_failed(failed, name)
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
    overrides: dict[str, dict[str, str]] | None = None,
) -> sm.FieldMapping:
    tables = dict(sm.CORE_TEXT_TABLES)
    if include_dialogue:
        tables.update(sm.DIALOGUE_SOURCES)
    sources: dict[str, sm.SourceFieldMapping] = {}
    for src, fields in tables.items():
        fmap = {c: c.rpartition(".")[2] for c in fields}
        if overrides and src in overrides:
            fmap.update(overrides[src])
        sources[src] = sm.SourceFieldMapping(fields=fmap)
    return sm.FieldMapping(version=version, sources=sources)


def _base_textmaps(version: str) -> tuple[dict[str, str], dict[str, str]]:
    mod = {
        "7.1": ("旧版蒙德诗歌", "Old Mondstadt ballad"),
        "7.2.50": ("测试版初稿蒙德诗歌", "Beta draft Mondstadt ballad"),
        "7.2.51": ("测试版修订蒙德诗歌", "Beta revised Mondstadt ballad"),
    }.get(version, ("新版蒙德诗歌", "New Mondstadt ballad"))
    chs: dict[str, str] = {}
    en: dict[str, str] = {}
    for idx, line in enumerate(_TM_RAW.splitlines()):
        tid, c_val, e_val = line.split("\t")
        chs[tid], en[tid] = c_val, e_val
        if idx == 0:
            chs[str(TM_MODIFIED)], en[str(TM_MODIFIED)] = mod
        elif idx == 2:
            chs[str(TM_WHITESPACE)] = en[str(TM_WHITESPACE)] = "   \n\t  "
            chs[str(TM_RICH_NORMALIZE)], en[str(TM_RICH_NORMALIZE)] = _RICH_CHS, _RICH_EN
    if version != "7.1":
        chs[str(TM_ADDED_REL)] = "七点二新篇章：风花之歌"
        en[str(TM_ADDED_REL)] = "Seven-point-two chapter: Song of Windblume"
    if version == "7.2.51":
        chs[str(TM_ADDED_BETA)] = "测试服独占秘闻"
        en[str(TM_ADDED_BETA)] = "Beta exclusive secret lore"
    return chs, en


def _dn(
    nid: int,
    ch: int,
    nxt: list[int] | None = None,
    role: str = str(NPC_AMBER),
    rt: str = "TALK_ROLE_NPC",
    rn: int = 0,
    tl: int = 0,
    sh: str = "TALK_SHOW_DEFAULT",
    ic: str = "",
) -> dict[str, object]:
    cols = "id nextDialogs talkRole talkContentTextMapHash talkRoleNameTextMapHash talkShowType"
    d = _row(cols, (nid, nxt or [], {"type": rt, "id": role}, ch, rn, sh))
    if tl:
        d["talkTitleTextMapHash"] = tl
    if ic:
        d["optionIcon"] = ic
    return d


def _build_dialogue_files(*, is_prev: bool, pad: bool) -> dict[str, str]:
    a, k, p = NPC_AMBER, NPC_KAEYA, NPC_PAIMON
    anec = [
        (ANECDOTE_EXISTING_ID, a, [STORYBOARD_EXISTING_ID], TM_ANEC_OLD_TITLE, TM_ANEC_OLD_DESC)
    ]
    rem = [(9101, 9102, TM_SPEAKER_REMINDER, TM_DL_REM_1)]
    rem.append((9102, 0, TM_SPEAKER_REMINDER, TM_DL_REM_2))
    if not is_prev:
        anec.append((ANECDOTE_NEW_ID, k, [STORYBOARD_NEW_ID], TM_ANEC_NEW_TITLE, TM_ANEC_NEW_DESC))
        rem.append((9103, 0, TM_SPEAKER_REMINDER, TM_DL_REM_SOLO))
    nt, gt = "MAINQUEST_TAG_NONE", "MAINQUEST_TAG_GUIDE"
    q_b, q_e = MQ_AQ_START * 100 + 1, MQ_AQ_END * 100 + 1
    mq_c = (
        "id chapterId series type mainQuestTag activityId "
        "suggestTrackMainQuestList titleTextMapHash descTextMapHash"
    )
    s1, s2 = TM_MQ_AQ_START_TITLE, TM_MQ_AQ_START_DESC
    mq_r = [
        (MQ_AQ_START, CHAPTER_ID, 1, "AQ", nt, ACTIVITY_ID, [MQ_AQ_END], s1, s2),
        (MQ_AQ_END, CHAPTER_ID, 1, "AQ", gt, 0, [], TM_MQ_AQ_END_TITLE, TM_MQ_AQ_END_DESC),
        (MQ_WQ_SOLO, 0, 0, "WQ", gt, 0, [], TM_MQ_WQ_TITLE, TM_MQ_WQ_DESC),
        (MQ_COOP, 0, 0, "LQ", nt, 0, [], TM_MQ_COOP_TITLE, TM_MQ_COOP_DESC),
    ]
    ch_c = "id beginQuestId endQuestId style groupId chapterTitleTextMapHash chapterNumTextMapHash"
    ch_r = [(CHAPTER_ID, q_b, q_e, "CHAPTER_STYLE_TYPE_AQ", CHAPTER_ID, TM_CH_TITLE, TM_CH_NUM)]
    qc_r = [
        (CHAPTER_ID * 10000 + 1, CHAPTER_ID, MQ_AQ_START, 1),
        (CHAPTER_ID * 10000 + 2, CHAPTER_ID, MQ_AQ_END, 2),
    ]
    tk_r = [
        (40001, MQ_AQ_START, 50001, "TALK_NORMAL_QUEST"),
        (40004, MQ_WQ_SOLO, 50041, "TALK_NORMAL_QUEST"),
        (40006, ACTIVITY_ID, 50061, "TALK_ACTIVITY"),
    ]
    npcs = [(a, TM_NPC_AMBER), (k, TM_NPC_KAEYA), (p, TM_NPC_PAIMON)]
    amq_r, tk_p = [(ACTIVITY_ID, [MQ_AQ_START])], "ExcelBinOutput/TalkExcelConfigData_Main.json"
    files: dict[str, str] = {
        sm.NPC_TABLE: _rows("id nameTextMapHash", npcs),
        sm.GADGET_TABLE: _rows("id nameTextMapHash", [(GADGET_SIGN, TM_GADGET_SIGN)]),
        sm.NEW_ACTIVITY_TABLE: _rows("activityId nameTextMapHash", [(ACTIVITY_ID, TM_ACT_NAME)]),
        sm.CHAPTER_TABLE: _rows(ch_c, ch_r),
        sm.MAIN_QUEST_TABLE: _rows(mq_c, mq_r),
        sm.NEW_ACTIVITY_MAIN_QUEST_TABLE: _rows("activityType questIdList", amq_r),
        sm.ANECDOTE_TABLE: _rows("id npcId storyboardIds titleTextMapHash descTextMapHash", anec),
        sm.REMINDER_TABLE: _rows("id nextReminderId speakerTextMapHash contentTextMapHash", rem),
        sm.QUEST_CODEX_TABLE: _rows("id chapterId parentQuestId sortOrder", qc_r),
        tk_p: _rows("id questId initDialog loadType", tk_r),
    }
    ic, tl, u, t = "UI_Icon_Intee_Talk", TM_TITLE_KNIGHT, TM_DL_UNLINKED, "BinOutput/Talk"
    sa, sk, sp, n5 = str(a), str(k), str(p), [] if is_prev else [50005]
    pl, fs = "TALK_ROLE_PLAYER", "TALK_SHOW_FORCE_SELECT"
    aq = [
        _dn(50001, TM_DL_AQ_1, [50002], sa, rn=TM_OVERRIDE_MYSTERY, tl=tl, ic=ic),
        _dn(50002, TM_DL_AQ_2, [50003, 50004], sp),
        _dn(50003, TM_DL_AQ_CHOICE_A, n5, "", pl, sh=fs, ic=ic),
        _dn(50004, TM_DL_AQ_CHOICE_B, n5, "", pl),
    ]
    if not is_prev:
        aq.append(_dn(50005, TM_DL_AQ_NEW_LINE, role="", rt="TALK_ROLE_MATE_AVATAR"))
    unl = [_dn(50091, u, role=sk, rn=TM_NPC_KAEYA, tl=tl, ic=ic)]
    if pad:
        unl += [_dn(59000 + i, u, role=sa, rn=TM_NPC_AMBER, tl=tl, ic=ic) for i in range(16)]
    c1 = _dn(55001, TM_DL_COOP_1, [55002], sa, rn=TM_NPC_AMBER, ic=ic)
    c2 = _dn(55002, TM_DL_AQ_2, role=sp)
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
        (cf, 45001, "COOP", [c1, c2]),
    ]
    if not is_prev:
        q2 = [_dn(50021, TM_DL_AQ_NEW_CONV, [50022], sa), _dn(50022, TM_SHARED_DIALOGUE, role=sa)]
        s8 = [_dn(50081, TM_DL_ANEC_NEW, role=sk)]
        talks += [("Quest/40002", 40002, "QUEST", q2), ("Storyboard/40008", 40008, "FREE", s8)]
    for sub, tid, tt, ns in talks:
        files[f"{t}/{sub}.json"] = _j({"talkId": tid, "type": tt, "dialogList": ns})
    gd = [_dn(60001, TM_DL_GLOBAL_1, [60002], sp), _dn(60002, TM_DL_GLOBAL_2, role=sa)]
    sbs = [(STORYBOARD_EXISTING_ID, 40007, 50071, a)]
    if not is_prev:
        gd.append(_dn(60003, TM_DL_GLOBAL_SOLO, role=sk))
        sbs.append((STORYBOARD_NEW_ID, 40008, 50081, k))
    files[sm.GLOBAL_DIALOG_PATH] = _j({"dialogList": gd})
    sq_c = "subId order descTextMapHash stepDescTextMapHash finishCond"
    qt_c = "id initDialog nextTalks beginCondComb beginCond"

    def _sq(mq: int, tid: int) -> dict[str, object]:
        fc = [{"type": "QUEST_CONTENT_COMPLETE_TALK", "param": [tid, 0]}]
        return _row(sq_c, (mq * 100 + 1, 1, TM_SQ_DESC, TM_SQ_STEP, fc))

    def _qt(tid: int, init_d: int, nxt: list[int], sub: int | None) -> dict[str, object]:
        c = [] if sub is None else [{"type": "QUEST_COND_STATE_EQUAL", "param": [str(sub), "2"]}]
        return _row(qt_c, (tid, init_d, nxt, "LOGIC_AND", c))

    e1 = _dn(51001, TM_DL_QUEST_EMBED, [51002], sp, rn=TM_NPC_PAIMON, tl=tl, ic=ic)
    q1_t = [_qt(40001, 50001, [40003], q_b), _qt(40003, 50031, [], None)]
    q2_t = [] if is_prev else [_qt(40002, 50021, [], q_e)]
    q1_d = {"id": MQ_AQ_START, "subQuests": [_sq(MQ_AQ_START, 40001)], "talks": q1_t}
    q1_d["dialogList"] = [e1, _dn(51002, TM_DL_AQ_2, role=sa)]
    q2_d = {"id": MQ_AQ_END, "subQuests": [_sq(MQ_AQ_END, 40002)], "talks": q2_t, "dialogList": []}
    files[f"BinOutput/Quest/{MQ_AQ_START}.json"] = _j(q1_d)
    files[f"BinOutput/Quest/{MQ_AQ_END}.json"] = _j(q2_d)
    ag = {"activityId": ACTIVITY_ID, "talks": [{"id": 40006, "initDialog": 50061}]}
    gg = {"talks": [{"id": 40005, "questId": MQ_WQ_SOLO, "initDialog": 50051}]}
    files[f"{t}/ActivityGroup/{ACTIVITY_ID}.json"] = _j(ag)
    files[f"{t}/GadgetGroup/1.json"] = _j(gg)
    for gid, tid, init_d, npc_id in sbs:
        t_row = [{"id": tid, "questId": gid, "initDialog": init_d, "npcId": [npc_id]}]
        files[f"{t}/StoryboardGroup/{gid}.json"] = _j({"groupId": gid, "talks": t_row})
    codex_items = [
        {
            "itemId": 1,
            "itemType": "SingleDialog",
            "nextItemId": 2,
            "dialogs": [{"soundId": 50001, "text": {"textId": TM_DL_AQ_1}}],
        },
        {
            "itemId": 2,
            "itemType": "SingleDialog",
            "nextItemId": 3,
            "dialogs": [{"soundId": 50002, "text": {"textId": TM_DL_AQ_2}}],
        },
        {
            "itemId": 3,
            "itemType": "Video",
            "cutsceneIndex": q_b,
        },
    ]
    files[f"BinOutput/CodexQuest/{MQ_AQ_START}.json"] = _j(
        {
            "mainQuestId": MQ_AQ_START,
            "subQuests": [{"subQuestTitle": {"textId": TM_SQ_DESC}, "items": codex_items}],
        }
    )
    files[f"BinOutput/Cutscene/{q_b}.json"] = _j(
        {
            "normal": {
                "damageRatio": "VIDEO",
                "videoConfig": {"videoName": "Intro.usm", "subtitleId": 50003},
            }
        }
    )
    return files


def _extend_beta_dialogue_files(files: dict[str, str], *, version: str, pad: bool) -> None:
    _ = pad
    npcs = json.loads(files[sm.NPC_TABLE])
    npcs.extend(
        [
            {"id": NPC_BETA_ONLY, "nameTextMapHash": TM_NPC_BETA_ONLY},
            {"id": NPC_BETA_META, "nameTextMapHash": TM_NPC_BETA_META},
        ]
    )
    files[sm.NPC_TABLE] = _j(npcs)

    quests = json.loads(files[sm.MAIN_QUEST_TABLE])
    quests.append(
        {
            "id": MQ_BETA_NEW,
            "chapterId": 0,
            "series": 0,
            "type": "WQ",
            "mainQuestTag": "MAINQUEST_TAG_NONE",
            "activityId": 0,
            "suggestTrackMainQuestList": [],
            "titleTextMapHash": TM_MQ_BETA_NEW_TITLE,
            "descTextMapHash": TM_MQ_BETA_NEW_DESC,
        }
    )
    if version == "7.2.51":
        quests.append(
            {
                "id": MQ_BETA_REDACTED,
                "chapterId": 0,
                "series": 0,
                "type": "WQ",
                "mainQuestTag": "MAINQUEST_TAG_NONE",
                "activityId": 0,
                "suggestTrackMainQuestList": [],
                "titleTextMapHash": TM_MQ_BETA_RED_TITLE,
                "descTextMapHash": TM_MQ_BETA_RED_DESC,
            }
        )
    files[sm.MAIN_QUEST_TABLE] = _j(quests)

    tk_path = "ExcelBinOutput/TalkExcelConfigData_Main.json"
    tk_rows = json.loads(files[tk_path])
    tk_rows.append(
        {
            "id": 40101,
            "questId": MQ_BETA_NEW,
            "initDialog": 54001,
            "loadType": "TALK_NORMAL_QUEST",
        }
    )
    if version == "7.2.51":
        tk_rows.append(
            {
                "id": 40201,
                "questId": MQ_BETA_REDACTED,
                "initDialog": 54021,
                "loadType": "TALK_NORMAL_QUEST",
            }
        )
    files[tk_path] = _j(tk_rows)

    beta_next = [54002] if version == "7.2.51" else []
    beta_nodes = [_dn(54001, TM_DL_BETA_MOD_REF, beta_next, str(NPC_BETA_ONLY))]
    if version == "7.2.51":
        beta_nodes.append(_dn(54002, TM_ADDED_BETA, role=str(NPC_BETA_ONLY)))
    files["BinOutput/Talk/Quest/40101.json"] = _j(
        {"talkId": 40101, "type": "QUEST", "dialogList": beta_nodes}
    )
    files[f"BinOutput/Quest/{MQ_BETA_NEW}.json"] = _j(
        {
            "id": MQ_BETA_NEW,
            "subQuests": [
                {
                    "subId": MQ_BETA_NEW * 100 + 1,
                    "order": 1,
                    "descTextMapHash": TM_SQ_DESC,
                    "stepDescTextMapHash": TM_SQ_STEP,
                    "finishCond": [{"type": "QUEST_CONTENT_COMPLETE_TALK", "param": [40101, 0]}],
                }
            ],
            "talks": [
                {
                    "id": 40101,
                    "initDialog": 54001,
                    "nextTalks": [],
                    "beginCondComb": "LOGIC_AND",
                    "beginCond": [
                        {
                            "type": "QUEST_COND_STATE_EQUAL",
                            "param": [str(MQ_BETA_NEW * 100 + 1), "2"],
                        }
                    ],
                    "npcId": [NPC_BETA_ONLY],
                }
            ],
            "dialogList": [],
        }
    )
    if version == "7.2.51":
        red_node = _dn(54021, TM_DL_BETA_REDACTED_HASH, role=str(NPC_PAIMON))
        files["BinOutput/Talk/Quest/40201.json"] = _j(
            {"talkId": 40201, "type": "QUEST", "dialogList": [red_node]}
        )
        files[f"BinOutput/Quest/{MQ_BETA_REDACTED}.json"] = _j(
            {
                "id": MQ_BETA_REDACTED,
                "subQuests": [
                    {
                        "subId": MQ_BETA_REDACTED * 100 + 1,
                        "order": 1,
                        "descTextMapHash": TM_SQ_DESC,
                        "stepDescTextMapHash": TM_SQ_STEP,
                        "finishCond": [
                            {"type": "QUEST_CONTENT_COMPLETE_TALK", "param": [40201, 0]}
                        ],
                    }
                ],
                "talks": [
                    {
                        "id": 40201,
                        "initDialog": 54021,
                        "nextTalks": [],
                        "beginCondComb": "LOGIC_AND",
                        "beginCond": [
                            {
                                "type": "QUEST_COND_STATE_EQUAL",
                                "param": [str(MQ_BETA_REDACTED * 100 + 1), "2"],
                            }
                        ],
                        "npcId": [NPC_BETA_META],
                    }
                ],
                "dialogList": [],
            }
        )


def build_snapshot_files(
    version: str, *, include_dialogue: bool = True, pad_for_schema_cli: bool = False
) -> dict[str, str]:
    chs, en = _base_textmaps(version)
    is_prev, is_beta, p = version == "7.1", version.startswith("7.2.5"), "ART/UI/Readable"
    if is_beta and include_dialogue:
        chs[str(TM_NPC_BETA_ONLY)], en[str(TM_NPC_BETA_ONLY)] = "测试先驱", "Beta Vanguard"
        chs[str(TM_NPC_BETA_META)], en[str(TM_NPC_BETA_META)] = "隐秘观察者", "Hidden Observer"
        chs[str(TM_MQ_BETA_NEW_TITLE)], en[str(TM_MQ_BETA_NEW_TITLE)] = (
            "测试新章",
            "Beta New Chapter",
        )
        chs[str(TM_MQ_BETA_NEW_DESC)], en[str(TM_MQ_BETA_NEW_DESC)] = (
            "测试服新增任务说明。",
            "Beta added quest description.",
        )
        chs[str(TM_MQ_BETA_RED_TITLE)], en[str(TM_MQ_BETA_RED_TITLE)] = (
            "保密章节",
            "Redacted Chapter",
        )
        chs[str(TM_MQ_BETA_RED_DESC)], en[str(TM_MQ_BETA_RED_DESC)] = (
            "保密任务说明。",
            "Redacted quest description.",
        )
        if version == "7.2.50":
            chs[str(TM_DL_BETA_MOD_REF)], en[str(TM_DL_BETA_MOD_REF)] = (
                "测试改动前文本",
                "Beta pre-edit text",
            )
        else:
            chs[str(TM_DL_BETA_MOD_REF)], en[str(TM_DL_BETA_MOD_REF)] = (
                "测试改动后文本",
                "Beta post-edit text",
            )
            chs[str(TM_DL_WQ_1)], en[str(TM_DL_WQ_1)] = (
                "测试服修订：野外遗迹发现古老铭文。",
                "Beta revised: Ancient runes discovered in the ruins.",
            )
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
    if is_beta and include_dialogue and version == "7.2.51":
        cust.append((4, TM_ADDED_BETA, TM_ADDED_BETA))
    mtm = [("HERO_M", TM_MTM_HERO_M), ("HERO_F", TM_MTM_HERO_F)]
    rel_r, cos_r = [(75510, TM_RELIQUARY_NAME, 60001)], [(200101, TM_COSTUME_NAME, 60001)]
    fly_r, wpn_r = [(140001, TM_FLYCLOAK_NAME, 60001)], [(11401, TM_WEAPON_NAME, 60002)]
    files: dict[str, str] = {
        "TextMap/TextMapCHS.json": _j(chs),
        "TextMap/TextMapEN.json": _j(en),
        sm.MANUAL_TEXTMAP_TABLE: _rows("textMapId textMapContentTextMapHash", mtm),
        sm.LOCALIZATION_TABLE: _rows("id scPath enPath", loc),
        sm.DOCUMENT_TABLE: _rows("id contentLocalizedIds titleTextMapHash", doc),
        sm.WEAPON_TABLE: _rows("id nameTextMapHash storyId", wpn_r),
        sm.RELIQUARY_TABLE: _rows("id nameTextMapHash storyId", rel_r),
        sm.AVATAR_COSTUME_TABLE: _rows("skinId nameTextMapHash itemId", cos_r),
        sm.AVATAR_FLYCLOAK_TABLE: _rows("flycloakId nameTextMapHash materialId", fly_r),
        "ExcelBinOutput/CustomItemExcelConfigData.json": _rows("id nameTextMapHash obfHash", cust),
        "Subtitle/CHS/Intro_CHS.srt": (
            f"1\n00:00:01,000 --> 00:00:0{3 if is_prev else 4},000\n风起字幕正文\n"
        ),
        "Subtitle/CHS/Intro_CHS.txt": "应被SRT覆盖的旧字幕",
        "Subtitle/EN/Intro_EN.srt": (
            f"1\n00:00:01,000 --> 00:00:0{3 if is_prev else 4},000\nWindrise subtitle body\n"
        ),
    }
    if not is_beta:
        c2, e2 = ("旧词", "old") if is_prev else ("新词", "new")
        files["Readable/CHS/BookWind_CHS.txt"] = f"第一段风之诗。\n第二段{c2}。"
        files["Readable/EN/BookWind_EN.txt"] = f"First verse of wind.\nSecond {e2} line."
        files["Readable/CHS/WeaponSkyward_CHS.txt"] = "天空之刃曾守护高塔。"
        files["Readable/EN/WeaponSkyward_EN.txt"] = "Skyward Blade once guarded the spire."
    if include_dialogue:
        files.update(_build_dialogue_files(is_prev=is_prev, pad=pad_for_schema_cli))
        if is_beta:
            _extend_beta_dialogue_files(files, version=version, pad=pad_for_schema_cli)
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

    def _mk(name: str, pfx: str, vers: tuple[str, ...], dlg: bool) -> tuple[Path, dict[str, str]]:
        r, pad = repos / name, pad_for_schema_cli
        cs = [
            (f"{pfx} {v}", build_snapshot_files(v, include_dialogue=dlg, pad_for_schema_cli=pad))
            for v in vers
        ]
        return r, dict(zip(vers, make_git_repo(r, cs), strict=True))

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
    dlg_overrides = {
        sm.CHAPTER_TABLE: {"groupId": "groupId"},
        sm.BINOUTPUT_CODEX_QUEST_GROUP: {"subQuests.items.cutsceneIndex": "cutsceneIndex"},
        sm.BINOUTPUT_QUEST_GROUP: {"talks.npcId": "npcId"},
    }
    for v, dlg in (("7.1", rel_dialogue), ("7.2", rel_dialogue), ("7.2.5x", beta_dialogue)):
        fm = canonical_field_mapping(
            v, include_dialogue=dlg, overrides=dlg_overrides if dlg else None
        )
        save_field_mapping(fm, sdir / f"field_mappings_{v}.json")
    ro = {"cbt3": str(cbt3), "rel-current": str(rel_r)}
    all_s = {**ro, "beta-primary": str(beta_r), "beta-readable": str(br_r)}
    src = write_json(root / "sources.json", all_s)
    src_ro = write_json(root / "sources_rel_only.json", ro)
    return SyntheticWorkspace(
        root, cbt3, rel_r, beta_r, br_r, reg, subs, sdir, src, src_ro, rel_s, beta_s, br_s
    )


def load_synthetic_workspace(root: Path) -> SyntheticWorkspace:
    repos = root / "repos"
    cfg = root / "config"
    reg = cfg / "registry.json"
    reg_d = msgspec.json.decode(reg.read_bytes(), type=dict[str, dict[str, object]])

    def _commits(sid: str) -> dict[str, str]:
        raw = reg_d[sid]["commits"]
        assert isinstance(raw, dict)
        return {str(k): str(v) for k, v in raw.items()}

    return SyntheticWorkspace(
        root=root,
        cbt3_dir=repos / "cbt3",
        rel_repo=repos / "rel-current",
        beta_primary_repo=repos / "beta-primary",
        beta_readable_repo=repos / "beta-readable",
        registry_path=reg,
        substitutions_path=cfg / "substitutions.json",
        schemas_dir=cfg / "schemas",
        sources_path=root / "sources.json",
        sources_rel_only_path=root / "sources_rel_only.json",
        rel_shas=_commits("rel-current"),
        beta_primary_shas=_commits("beta-primary"),
        beta_readable_shas=_commits("beta-readable"),
    )


def shared_compiled_bundle(
    tmp_path_factory: pytest.TempPathFactory,
    name: str,
    ws: SyntheticWorkspace,
    *,
    rel_only: bool,
) -> tuple[Path, bm.Manifest]:
    bundle_dir = (
        shared_fixture_dir(
            tmp_path_factory,
            name,
            lambda d: compile_synthetic_bundle(ws, d / "dist", rel_only=rel_only),
        )
        / "dist"
    )
    return bundle_dir, read_manifest_with_sha256(bundle_dir)[0]


def compile_synthetic_bundle(
    ws: SyntheticWorkspace, out_dir: Path, *, rel_only: bool = False, pack_path: Path | None = None
) -> bm.Manifest:
    src = ws.sources_rel_only_path if rel_only else ws.sources_path
    return build_bundle(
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
        self._blobs: dict[str, bytes] = {}
        for k, v in files.items():
            b = v if isinstance(v, bytes) else (v if isinstance(v, str) else _j(v)).encode()
            self._blobs[normalize_rel_path(k)] = b
        self._sorted_keys: tuple[str, ...] = tuple(sorted(self._blobs))

    def list_files(self, prefix: str | None = None) -> tuple[str, ...]:
        return filter_files_by_prefix(self._sorted_keys, prefix)

    def has_file(self, path: str) -> bool:
        return normalize_rel_path(path) in self._blobs

    def read_bytes(self, path: str) -> bytes:
        norm = normalize_rel_path(path)
        if norm not in self._blobs:
            raise FileNotFoundError(norm)
        return self._blobs[norm]

    def close(self) -> None:
        return None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def make_text_pipeline_result(
    *,
    versions: list[bm.VersionRow],
    distinct_texts: list[bm.DistinctTextRow],
    text_records: list[bm.TextRecordRow],
    latest_rel_code: int | None,
    previous_rel_code: int | None = None,
    latest_beta_code: int | None = None,
    previous_beta_base_code: int | None = None,
    excel_files: list[bm.ExcelFileRow] | None = None,
    excel_refs: list[bm.ExcelRefRow] | None = None,
    changelog_entries: list[bm.ChangelogEntryRow] | None = None,
) -> TextPipelineResult:
    refs = list(excel_refs) if excel_refs is not None else []
    if excel_files is not None:
        files = list(excel_files)
    else:
        flags: dict[str, list[bool]] = {}
        for ref in refs:
            flag = flags.setdefault(ref.filename, [False, False])
            flag[0], flag[1] = flag[0] or bool(ref.in_rel), flag[1] or bool(ref.in_beta)
        files = [
            bm.ExcelFileRow(file_id=idx, filename=name, in_rel=flag[0], in_beta=flag[1])
            for idx, (name, flag) in enumerate(sorted(flags.items()), 1)
        ]
    return TextPipelineResult(
        versions=versions,
        distinct_texts=distinct_texts,
        text_records=text_records,
        readable_titles=[],
        excel_files=files,
        excel_refs=refs,
        changelog_entries=list(changelog_entries) if changelog_entries is not None else [],
        latest_rel_code=latest_rel_code,
        previous_rel_code=previous_rel_code,
        latest_beta_code=latest_beta_code,
        previous_beta_base_code=previous_beta_base_code,
        effective_latest_rel={"TextMap": latest_rel_code, "Readable": None, "Subtitle": None},
        effective_latest_beta={"TextMap": latest_beta_code, "Readable": None, "Subtitle": None},
    )


def build_dialogue_test_bundle(
    raw: RawDialogueSnapshot,
    *,
    tm_chs: Mapping[str, str],
    tm_en: Mapping[str, str],
    text_keys: Sequence[str],
    out_dir: Path,
    version_code: int = 70200,
    version_label: str = "7.2",
    previous_baseline: DialogueBaselineSnapshot | None = None,
) -> Path:
    dtexts, trecords = list[bm.DistinctTextRow](), list[bm.TextRecordRow]()
    ids_chs, ids_en = dict[str, int](), dict[str, int]()
    dk = "doc_id locale text_source text value_first_seen_code in_latest_rel in_latest_beta has_rel"
    tk_k = "doc_id locale text_source text_key pair_first_seen_code spans_rel spans_all"
    tk_k += " in_latest_rel in_latest_beta has_rel"
    nid, vc, vl = 1, version_code, version_label
    for loc, tm, id_map in (("CHS", tm_chs, ids_chs), ("EN", tm_en, ids_en)):
        for tk in text_keys:
            if tk in tm:
                did, nid = nid, nid + 1
                id_map[tk] = did
                dt_d = _row(dk, (did, loc, "TextMap", tm[tk], vc, True, False, True))
                tr_d = _row(tk_k, (did, loc, "TextMap", tk, vc, vl, vl, True, False, True))
                dtexts.append(msgspec.convert(dt_d, bm.DistinctTextRow))
                trecords.append(msgspec.convert(tr_d, bm.TextRecordRow))
    built = build_dialogue_snapshot(
        raw,
        doc_id_by_key_chs=ids_chs,
        doc_id_by_key_en=ids_en,
        raw_textmap_chs=tm_chs,
        raw_textmap_en=tm_en,
        substitutions=default_substitutions(),
        previous_baseline=previous_baseline,
    )
    vk = "code label channel seq_idx has_textmap has_readable has_subtitle"
    ver = msgspec.convert(_row(vk, (vc, vl, "REL", 0, True, False, False)), bm.VersionRow)
    res = make_text_pipeline_result(
        versions=[ver], distinct_texts=dtexts, text_records=trecords, latest_rel_code=vc
    )
    build_bundle_from_pipeline_result(
        res, out_dir, dialogue=built, heap_size=15_000_000, num_threads=1
    )
    return out_dir
