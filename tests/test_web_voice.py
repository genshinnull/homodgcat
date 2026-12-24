from __future__ import annotations

import http.server
import importlib
import json
import sqlite3
import threading
from collections.abc import Generator
from compression import zstd
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import override

import anyio
import pytest
from click.testing import CliRunner
from litestar import Litestar
from litestar.testing import AsyncTestClient

from homodgcat.bundle.manifest import build_manifest, write_manifest
from homodgcat.bundle.models import (
    LOCALE_CHS,
    LOCALE_EN,
    REF_KIND_DIALOGUE,
    SQLITE_FILENAME,
    TEXT_SOURCE_TEXTMAP,
    EffectiveLatest,
    EffectiveLatestChannel,
)
from homodgcat.cli import main as cli_group
from homodgcat.core.tokenize import normalize_for_search
from homodgcat.core.version import encode_version
from homodgcat.pipeline.schema_sql import INDEXES_DDL, TABLES_DDL
from homodgcat.pipeline.tantivy_writer import build_tantivy_indexes
from homodgcat.web.app import create_app
from homodgcat.web.models import WEB_EXPORTED_TYPES
from homodgcat.web.runner import (
    DevOptions,
    ServeOptions,
    WebBuildOptions,
    build_dev_env,
    build_serve_env,
    build_web_build_env,
)
from homodgcat.web.settings import WebSettings, load_web_settings, normalize_voice_url
from homodgcat.web.state import WebRuntime
from homodgcat.web.typegen import render_typescript_types
from homodgcat.web.voice import (
    LOCAL_VOICE_BASE_URL,
    VOICE_INDEX_FILENAME,
    ByteRange,
    VoiceIndex,
    VoiceManager,
    etag_matches,
    parse_byte_range,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
WEB_ROOT = REPO_ROOT / "web"


def _make_voice_index_bytes(
    rows: list[tuple[str, ...]],
    *,
    languages: list[str] | None = None,
    revision: str = "rev000000001",
    ext: str = ".m4a",
    mime_type: str = "audio/mp4",
    fmt: str = "m4a",
    schema_version: int = 1,
) -> bytes:
    langs = ["zh-cn", "en-us"] if languages is None else languages
    meta = {
        "schema_version": schema_version,
        "format": fmt,
        "ext": ext,
        "mime_type": mime_type,
        "languages": langs,
        "revision": revision,
        "generated_at_utc": "2026-12-24T00:00:00Z",
    }
    lines = [
        "# " + json.dumps(meta, separators=(",", ":")),
        "\t".join(["stem", *langs]),
        *("\t".join(row) for row in sorted(rows, key=lambda r: r[0])),
    ]
    payload = ("\n".join(lines) + "\n").encode("utf-8")
    return zstd.compress(payload)


def _make_stub_web_env(tmp_path: Path) -> tuple[Path, Path]:
    web_root = tmp_path / "web"
    templates_dir = web_root / "templates"
    templates_dir.mkdir(parents=True, exist_ok=True)
    (templates_dir / "base.html.j2").write_text(
        (WEB_ROOT / "templates" / "base.html.j2").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    public_dir = web_root / "public"
    public_dir.mkdir(exist_ok=True)
    (public_dir / "favicon.ico").write_bytes(b"\x00\x00\x01\x00ico-stub")
    assets_dir = web_root / "dist"
    (assets_dir / "assets").mkdir(parents=True, exist_ok=True)
    (assets_dir / "favicon.ico").write_bytes(b"\x00\x00\x01\x00ico-stub")
    (assets_dir / "assets" / "main-test1234.js").write_text("console.log('ok');", encoding="utf-8")
    (assets_dir / "assets" / "main-test1234.css").write_text("body {}", encoding="utf-8")
    manifest = {
        "src/main.ts": {
            "file": "assets/main-test1234.js",
            "css": ["assets/main-test1234.css"],
            "isEntry": True,
            "src": "src/main.ts",
        }
    }
    (assets_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return web_root, assets_dir


def _build_voice_dialogue_bundle(bundle_dir: Path) -> Path:
    bundle_dir.mkdir(parents=True, exist_ok=True)
    db_path = bundle_dir / SQLITE_FILENAME
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for ddl in (*TABLES_DDL, *INDEXES_DDL):
            conn.execute(ddl)
        v_rel = encode_version("7.3")
        conn.execute("INSERT INTO versions VALUES (?, '7.3', 'REL', 0, 1, 1, 1)", (v_rel,))
        conn.execute("INSERT INTO version_spans VALUES (1, '7.3', '7.3')")
        text_rows = [
            (1, LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "长顺台词一", "k1"),
            (2, LOCALE_EN, TEXT_SOURCE_TEXTMAP, "Changshun line one", "k1"),
            (3, LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "长顺双性别台词", "k2"),
            (4, LOCALE_EN, TEXT_SOURCE_TEXTMAP, "Changshun twin line", "k2"),
            (5, LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "测试服无音频台词", "k3"),
            (6, LOCALE_EN, TEXT_SOURCE_TEXTMAP, "Unindexed beta line", "k3"),
            (7, LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "未挂接对话台词", "k4"),
            (8, LOCALE_EN, TEXT_SOURCE_TEXTMAP, "Unattached talk line", "k4"),
            (9, LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "逸闻台词", "k5"),
            (10, LOCALE_EN, TEXT_SOURCE_TEXTMAP, "Anecdote line", "k5"),
            (11, LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "自由池第一页", "k6"),
            (12, LOCALE_EN, TEXT_SOURCE_TEXTMAP, "Pool page one", "k6"),
            (13, LOCALE_CHS, TEXT_SOURCE_TEXTMAP, "自由池第二页", "k7"),
            (14, LOCALE_EN, TEXT_SOURCE_TEXTMAP, "Pool page two", "k7"),
        ]
        conn.executemany(
            "INSERT INTO distinct_texts VALUES (?, ?, ?, ?, '', ?, 1, 0, 1)",
            [(doc_id, loc, src, txt, v_rel) for doc_id, loc, src, txt, _ in text_rows],
        )
        conn.executemany(
            "INSERT INTO text_records VALUES (?, ?, ?, ?, ?, 1, 1, 0, 1, ?, 0)",
            [
                (doc_id, loc, src, key, v_rel, REF_KIND_DIALOGUE)
                for doc_id, loc, src, _, key in text_rows
            ],
        )
        conn.execute("INSERT INTO talk_role_types VALUES (1, 'TALK_ROLE_NPC')")
        conn.execute(
            "INSERT INTO speakers VALUES "
            "(1, '长顺', 'Changshun', ?, ?, 1, 0, '[\"TALK_ROLE_NPC\"]', '[]', '[100]', '[]', "
            "7, 0, 0, 0, 0, 0)",
            (normalize_for_search("长顺"), normalize_for_search("Changshun")),
        )
        conn.executemany(
            "INSERT INTO dialogue_collections VALUES "
            "('REL', ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', ?, ?, ?, ?)",
            [
                (
                    "quest:1000",
                    "quest",
                    "AQ",
                    1000,
                    1000,
                    "测试任务",
                    "Voice Test Quest",
                    normalize_for_search("测试任务"),
                    normalize_for_search("Voice Test Quest"),
                    4,
                    2,
                    2,
                    4,
                ),
                (
                    "anecdote:1",
                    "anecdote",
                    None,
                    1,
                    1,
                    "测试逸闻",
                    "Voice Test Anecdote",
                    normalize_for_search("测试逸闻"),
                    normalize_for_search("Voice Test Anecdote"),
                    1,
                    1,
                    1,
                    1,
                ),
                (
                    "talk_type:FREE",
                    "talk_type",
                    None,
                    10,
                    None,
                    "自由对话",
                    "Free Talk",
                    normalize_for_search("自由对话"),
                    normalize_for_search("Free Talk"),
                    2,
                    2,
                    2,
                    2,
                ),
            ],
        )
        conn.execute(
            "INSERT INTO quests VALUES ('REL', 1000, 'quest:1000', NULL, 0, NULL, NULL, NULL)"
        )
        conn.execute(
            "INSERT INTO subquests VALUES ('REL', 100001, 1000, 1, '子任务', 'Subquest', '', '')"
        )
        conn.executemany(
            "INSERT INTO conversations VALUES "
            "(?, ?, ?, ?, 'talk', ?, 'FREE', ?, ?, 1, 0, NULL, '', '', 0, '')",
            [
                (1, "talk:10001", "quest:1000", 100001, 10001, 0, 3),
                (2, "talk:10002", "quest:1000", None, 10002, 1, 1),
                (3, "talk:20001", "anecdote:1", None, 20001, 0, 1),
                (4, "talk:30001", "talk_type:FREE", None, 30001, 0, 1),
                (5, "talk:30002", "talk_type:FREE", None, 30002, 1, 1),
            ],
        )
        conn.executemany(
            "INSERT INTO dialogue_lines VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, 1, NULL, NULL, 1, '100', 0, '', 1, 0)",
            [
                (1, 1, "quest:1000", 0, 10002101, "k1", 1, 2),
                (2, 1, "quest:1000", 1, 10002102, "k2", 3, 4),
                (3, 1, "quest:1000", 2, 10002103, "k3", 5, 6),
                (4, 2, "quest:1000", 0, 10002201, "k4", 7, 8),
                (5, 3, "anecdote:1", 0, 20001001, "k5", 9, 10),
                (6, 4, "talk_type:FREE", 0, 30001001, "k6", 11, 12),
                (7, 5, "talk_type:FREE", 0, 30002001, "k7", 13, 14),
            ],
        )
        conn.executemany(
            "INSERT INTO redacted_talks VALUES (?, 'REL', ?, ?, ?, 'talk', ?, 1, 1, 0, '[]', '[]')",
            [
                (1, "quest:1000", 0, 100001, 90001),
                (2, "quest:1000", 1, None, 90002),
                (3, "anecdote:1", 0, None, 90003),
                (4, "talk_type:FREE", 0, None, 90004),
                (5, "talk_type:FREE", 1, None, 90005),
            ],
        )
        conn.executemany(
            "INSERT INTO redacted_lines VALUES (?, 0, 0, ?, ?, '', '', '')",
            [
                (1, 9000101, "rk1"),
                (2, 9000201, "rk2"),
                (3, 9000301, "rk3"),
                (4, 9000401, "rk4"),
                (5, 9000501, "rk5"),
            ],
        )
        conn.executemany(
            "INSERT INTO dialogue_voice_refs VALUES (0, ?, ?, ?, ?, 1, 0)",
            [
                (10002101, 0, "VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_01", 0),
                (10002102, 0, "VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_02a", 2),
                (10002102, 1, "VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_02b", 1),
                (10002103, 0, "VO_AQ/VO_NPC/vo_MISSING_beta_only", 0),
                (10002201, 0, "VO_AQ/VO_NPC/vo_UNATTACHED_01", 0),
                (20001001, 0, "VO_EQ/vo_ANECDOTE_01", 0),
                (30001001, 0, "VO_FREETALK/vo_LISA_cn_only", 0),
                (30002001, 0, "VO_FREETALK/vo_POOL_page2", 0),
                (9000101, 0, "VO_AQ/VO_NPC/vo_REDACTED_subquest", 0),
                (9000201, 0, "VO_AQ/VO_NPC/vo_REDACTED_unattached", 0),
                (9000301, 0, "VO_EQ/vo_REDACTED_anecdote", 0),
                (9000401, 0, "VO_FREETALK/vo_REDACTED_pool_p1", 0),
                (9000501, 0, "VO_FREETALK/vo_REDACTED_pool_p2", 0),
            ],
        )
        conn.executemany(
            "INSERT INTO collection_speaker_counts VALUES ('REL', ?, 1, ?, ?, 0, '[]', '[]')",
            [
                ("quest:1000", 4, 4),
                ("anecdote:1", 1, 1),
                ("talk_type:FREE", 2, 2),
            ],
        )
        conn.commit()
    build_tantivy_indexes(bundle_dir, db_path, heap_size=15_000_000, num_threads=1, max_workers=1)
    manifest = build_manifest(
        bundle_dir=bundle_dir,
        latest_rel="7.3",
        previous_rel=None,
        latest_beta=None,
        previous_beta_base=None,
        effective_latest=EffectiveLatest(
            rel=EffectiveLatestChannel(
                textmap="7.3", readable="7.3", subtitle="7.3", dialogue="7.3"
            ),
            beta=None,
        ),
    )
    write_manifest(bundle_dir, manifest)
    return bundle_dir


def _build_voice_app(
    bundle_dir: Path,
    tmp_path: Path,
    *,
    voice_url: str | None = None,
    voice_dir: Path | None = None,
    voice_refresh_seconds: int = 0,
) -> Litestar:
    web_root, assets_dir = _make_stub_web_env(tmp_path)
    settings = WebSettings(
        bundle_dir=bundle_dir,
        web_root=web_root,
        bundle_output_dir=assets_dir,
        asset_url="/static/",
        dev_mode=False,
        debug=False,
        log_json=False,
        cache_max_entries=32,
        voice_url=voice_url,
        voice_dir=voice_dir,
        voice_refresh_seconds=voice_refresh_seconds,
    )
    return create_app(settings=settings, enable_vite=True)


@dataclass(slots=True)
class _RemoteServerState:
    status_code: int = 200
    payload: bytes = b""
    etag: str | None = '"etag-v1"'
    requests: list[tuple[str, str | None]] = field(default_factory=list)


@contextmanager
def _remote_voice_server(
    state: _RemoteServerState,
) -> Generator[str]:
    class _Handler(http.server.BaseHTTPRequestHandler):
        @override
        def log_message(self, format: str, *args: object) -> None:
            _ = (format, args)

        def do_GET(self) -> None:
            inm = self.headers.get("If-None-Match")
            state.requests.append((self.path, inm))
            if self.path != f"/{VOICE_INDEX_FILENAME}":
                self.send_response(404)
                self.end_headers()
                return
            if state.status_code != 200:
                self.send_response(state.status_code)
                self.end_headers()
                return
            if state.etag is not None and inm == state.etag:
                self.send_response(304)
                self.send_header("ETag", state.etag)
                self.end_headers()
                return
            body = state.payload
            self.send_response(200)
            self.send_header("Content-Type", "application/zstd")
            self.send_header("Content-Length", str(len(body)))
            if state.etag is not None:
                self.send_header("ETag", state.etag)
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


def test_voice_index_parsing_lookup_memory_and_validation() -> None:
    raw = _make_voice_index_bytes(
        [
            ("vo_aq/vo_npc/vo_lyaq001_6_changshun_01", "7.3", "7.3"),
            ("vo_aq/vo_npc/vo_lyaq001_6_changshun_02a", "7.3-2", "7.3"),
            ("vo_freetalk/vo_lisa/vo_dialog_mdaq025_lisa_01", "5.0", ""),
            ("vo_aq/popcorn _01", "6.1", "6.1"),
            ("vo_aq/mu'izz_02", "", "6.2"),
        ],
        revision="abc123def456",
    )
    index = VoiceIndex.from_zst_bytes(raw)
    assert index.revision == "abc123def456"
    assert index.languages == ("zh-cn", "en-us")
    assert index.ext == ".m4a"
    assert index.mime_type == "audio/mp4"
    assert index.stem_count == 5
    assert index.memory_bytes == 5 * (8 + 2)

    assert index.lookup("VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_02a") == {
        "zh-cn": "7.3-2",
        "en-us": "7.3",
    }
    assert index.lookup("vo_freetalk/vo_lisa/vo_dialog_mdaq025_lisa_01") == {"zh-cn": "5.0"}
    assert index.lookup("VO_AQ/popcorn _01") == {"zh-cn": "6.1", "en-us": "6.1"}
    assert index.lookup("VO_AQ/Mu'izz_02") == {"en-us": "6.2"}
    assert index.lookup("vo_aq/missing") is None
    assert index.lookup("") is None

    resolved = index.resolve_stems(
        [
            "VO_AQ/VO_NPC/vo_LYAQ001_6_changshun_01",
            "vo_aq/vo_npc/vo_lyaq001_6_changshun_01",
            "vo_aq/missing",
            "VO_FREETALK/VO_LISA/vo_dialog_mdaq025_lisa_01",
        ]
    )
    assert resolved == {
        "vo_aq/vo_npc/vo_lyaq001_6_changshun_01": {"zh-cn": "7.3", "en-us": "7.3"},
        "vo_freetalk/vo_lisa/vo_dialog_mdaq025_lisa_01": {"zh-cn": "5.0"},
    }

    cfg = index.to_config_view(LOCAL_VOICE_BASE_URL)
    assert cfg.base_url == "/_voice"
    assert cfg.ext == ".m4a"
    assert cfg.mime_type == "audio/mp4"
    assert cfg.languages == ["zh-cn", "en-us"]

    empty_idx = VoiceIndex.from_zst_bytes(_make_voice_index_bytes([], revision="empty000"))
    assert empty_idx.stem_count == 0
    assert empty_idx.lookup("vo_aq/anything") is None
    assert empty_idx.resolve_stems(["vo_aq/anything"]) == {}

    many_revs = _make_voice_index_bytes(
        [(f"vo_test/line_{i:04d}", f"r{i}", f"e{i}") for i in range(260)],
        revision="manyrevs",
    )
    wide_idx = VoiceIndex.from_zst_bytes(many_revs)
    assert wide_idx.stem_count == 260
    assert wide_idx.memory_bytes == 260 * (8 + 2 * 2)
    assert wide_idx.lookup("vo_test/line_0259") == {"zh-cn": "r259", "en-us": "e259"}

    four_lang = VoiceIndex.from_zst_bytes(
        _make_voice_index_bytes(
            [("vo_aq/a", "7.3", "7.3", "7.3", "")],
            languages=["zh-cn", "en-us", "ja-jp", "ko-kr"],
            revision="fourlang",
        )
    )
    assert four_lang.lookup("vo_aq/a") == {"zh-cn": "7.3", "en-us": "7.3", "ja-jp": "7.3"}

    for bad_bytes in (
        b"",
        b"not-zstd",
        zstd.compress(b"no-meta-line\nstem\tzh-cn\n"),
        _make_voice_index_bytes([], schema_version=2),
        _make_voice_index_bytes([], ext="m4a"),
        _make_voice_index_bytes([], languages=[]),
        _make_voice_index_bytes([], languages=["zh-cn", "zh-cn"]),
        _make_voice_index_bytes([], languages=["../bad"]),
        zstd.compress(
            b'# {"schema_version":1,"format":"m4a","ext":".m4a","mime_type":"audio/mp4",'
            b'"languages":["zh-cn"],"revision":"r1","generated_at_utc":"2026-01-01T00:00:00Z"}\n'
            b"stem\ten-us\n"
        ),
        zstd.compress(
            b'# {"schema_version":1,"format":"m4a","ext":".m4a","mime_type":"audio/mp4",'
            b'"languages":["zh-cn","en-us"],"revision":"r1",'
            b'"generated_at_utc":"2026-01-01T00:00:00Z"}\n'
            b"stem\tzh-cn\ten-us\n"
            b"vo_aq/bad_cols\t7.3\n"
        ),
        _make_voice_index_bytes([("vo_aq/dup", "7.3", "7.3"), ("vo_aq/dup", "7.4", "7.4")]),
    ):
        with pytest.raises((ValueError, zstd.ZstdError)):
            VoiceIndex.from_zst_bytes(bad_bytes)


def test_parse_byte_range_and_etag_matches() -> None:
    assert parse_byte_range("bytes=0-15", 100) == ByteRange(start=0, end=15)
    assert parse_byte_range("BYTES=10-200", 100) == ByteRange(start=10, end=99)
    assert parse_byte_range("bytes=90-", 100) == ByteRange(start=90, end=99)
    assert parse_byte_range("bytes=-10", 100) == ByteRange(start=90, end=99)
    assert parse_byte_range("bytes=-500", 100) == ByteRange(start=0, end=99)

    for unsat in (
        "bytes=100-105",
        "bytes=100-",
        "bytes=50-10",
        "bytes=-0",
        "bytes=-",
        "bytes=abc-10",
        "bytes=0-def",
        "bytes=0",
    ):
        assert parse_byte_range(unsat, 100) == "unsatisfiable", unsat
    assert parse_byte_range("bytes=0-0", 0) == "unsatisfiable"

    for ignored in ("", "items=0-5", "bytes=0-5, 10-15"):
        assert parse_byte_range(ignored, 100) == "ignore", ignored

    assert etag_matches('"abc"', '"abc"') is True
    assert etag_matches('W/"abc"', '"abc"') is True
    assert etag_matches('"other", W/"abc"', '"abc"') is True
    assert etag_matches("*", '"abc"') is True
    assert etag_matches('"nope"', '"abc"') is False
    assert etag_matches(None, '"abc"') is False


def test_voice_settings_runner_and_cli_validation(
    compiled_bundle_rel_only: tuple[Path, object],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle_dir, _ = compiled_bundle_rel_only
    voice_dir = tmp_path / "voice_archive"
    voice_dir.mkdir()

    monkeypatch.delenv("HOMODGCAT_VOICE_URL", raising=False)
    monkeypatch.delenv("HOMODGCAT_VOICE_DIR", raising=False)
    monkeypatch.delenv("HOMODGCAT_VOICE_REFRESH_SECONDS", raising=False)
    default_settings = load_web_settings()
    assert default_settings.voice_url is None
    assert default_settings.voice_dir is None
    assert default_settings.voice_refresh_seconds == 900

    assert (
        normalize_voice_url("https://storage.homodgcat.wiki/voice///")
        == "https://storage.homodgcat.wiki/voice"
    )
    assert normalize_voice_url("http://127.0.0.1:9000/") == "http://127.0.0.1:9000"

    monkeypatch.setenv("HOMODGCAT_VOICE_URL", "https://storage.homodgcat.wiki/voice/")
    monkeypatch.setenv("HOMODGCAT_VOICE_REFRESH_SECONDS", "0")
    url_settings = load_web_settings()
    assert url_settings.voice_url == "https://storage.homodgcat.wiki/voice"
    assert url_settings.voice_dir is None
    assert url_settings.voice_refresh_seconds == 0

    monkeypatch.setenv("HOMODGCAT_VOICE_DIR", str(voice_dir))
    with pytest.raises(ValueError, match="HOMODGCAT_VOICE_URL"):
        load_web_settings()

    monkeypatch.delenv("HOMODGCAT_VOICE_URL", raising=False)
    dir_settings = load_web_settings()
    assert dir_settings.voice_dir == voice_dir.resolve()
    assert dir_settings.voice_url is None

    monkeypatch.setenv("HOMODGCAT_VOICE_DIR", str(tmp_path / "missing_voice_dir"))
    with pytest.raises(ValueError, match="HOMODGCAT_VOICE_DIR"):
        load_web_settings()
    monkeypatch.delenv("HOMODGCAT_VOICE_DIR", raising=False)

    for bad_url in (
        "ftp://storage.homodgcat.wiki/voice",
        "not-a-url",
        "https://storage.homodgcat.wiki/voice?x=1",
        "https://storage.homodgcat.wiki/voice#frag",
        "https://storage.homodgcat.wiki/bad path",
    ):
        monkeypatch.setenv("HOMODGCAT_VOICE_URL", bad_url)
        with pytest.raises(ValueError, match="HOMODGCAT_VOICE_URL"):
            load_web_settings()
    monkeypatch.delenv("HOMODGCAT_VOICE_URL", raising=False)

    monkeypatch.setenv("HOMODGCAT_VOICE_REFRESH_SECONDS", "-1")
    with pytest.raises(ValueError, match="HOMODGCAT_VOICE_REFRESH_SECONDS"):
        load_web_settings()
    monkeypatch.delenv("HOMODGCAT_VOICE_REFRESH_SECONDS", raising=False)

    serve_env_url = build_serve_env(
        ServeOptions(bundle_dir=bundle_dir, voice_url="https://storage.homodgcat.wiki/voice")
    )
    assert serve_env_url["HOMODGCAT_VOICE_URL"] == "https://storage.homodgcat.wiki/voice"
    assert serve_env_url["HOMODGCAT_VOICE_DIR"] is None

    dev_env_dir = build_dev_env(DevOptions(bundle_dir=bundle_dir, voice_dir=voice_dir))
    assert dev_env_dir["HOMODGCAT_VOICE_DIR"] == str(voice_dir.resolve())
    assert dev_env_dir["HOMODGCAT_VOICE_URL"] is None

    web_build_env = build_web_build_env(
        WebBuildOptions(),
        web_root=WEB_ROOT,
        bundle_output_dir=WEB_ROOT / "dist",
    )
    assert web_build_env["HOMODGCAT_VOICE_URL"] is None
    assert web_build_env["HOMODGCAT_VOICE_DIR"] is None

    cli_main_module = importlib.import_module("homodgcat.cli.main")
    captured_serve: list[ServeOptions] = []
    captured_dev: list[DevOptions] = []
    monkeypatch.setattr(cli_main_module, "run_web_server", captured_serve.append)
    monkeypatch.setattr(cli_main_module, "run_dev_server", captured_dev.append)
    runner = CliRunner()

    for subcmd in ("serve", "dev"):
        help_out = runner.invoke(cli_group, [subcmd, "--help"]).stdout
        assert "--voice-url" in help_out and "HOMODGCAT_VOICE_URL" in help_out
        assert "--voice-dir" in help_out and "HOMODGCAT_VOICE_DIR" in help_out

    res_serve_url = runner.invoke(
        cli_group,
        ["serve", str(bundle_dir), "--voice-url", "https://storage.homodgcat.wiki/voice/"],
    )
    assert res_serve_url.exit_code == 0, res_serve_url.output
    assert captured_serve[-1].voice_url == "https://storage.homodgcat.wiki/voice"
    assert captured_serve[-1].voice_dir is None

    res_dev_dir = runner.invoke(
        cli_group,
        ["dev", str(bundle_dir), "--voice-dir", str(voice_dir)],
    )
    assert res_dev_dir.exit_code == 0, res_dev_dir.output
    assert captured_dev[-1].voice_dir == voice_dir.resolve()
    assert captured_dev[-1].voice_url is None

    conflict_res = runner.invoke(
        cli_group,
        [
            "serve",
            str(bundle_dir),
            "--voice-url",
            "https://storage.homodgcat.wiki/voice",
            "--voice-dir",
            str(voice_dir),
            "--json",
        ],
    )
    assert conflict_res.exit_code == 2
    assert json.loads(conflict_res.stdout)["error_type"] == "UsageError"

    env_conflict = runner.invoke(
        cli_group,
        ["dev", str(bundle_dir), "--voice-dir", str(voice_dir), "--json"],
        env={"HOMODGCAT_VOICE_URL": "https://storage.homodgcat.wiki/voice"},
    )
    assert env_conflict.exit_code == 2
    assert json.loads(env_conflict.stdout)["error_type"] == "UsageError"

    bad_url_res = runner.invoke(
        cli_group,
        ["serve", str(bundle_dir), "--voice-url", "ftp://bad", "--json"],
    )
    assert bad_url_res.exit_code == 2
    assert json.loads(bad_url_res.stdout)["error_type"] == "BadParameter"

    missing_dir_res = runner.invoke(
        cli_group,
        ["serve", str(bundle_dir), "--voice-dir", str(tmp_path / "nope"), "--json"],
    )
    assert missing_dir_res.exit_code == 1
    assert json.loads(missing_dir_res.stdout)["error_type"] == "FileNotFoundError"

    ts = render_typescript_types(WEB_EXPORTED_TYPES)
    assert "export interface VoiceConfigView {" in ts
    assert "voice_config?: VoiceConfigView | null;" in ts
    assert "voice_audio?: Record<string, Record<string, string>>;" in ts


@pytest.mark.anyio
async def test_disabled_by_default_voice_parity(tmp_path: Path) -> None:
    bundle_dir = _build_voice_dialogue_bundle(tmp_path / "bundle")
    app = _build_voice_app(bundle_dir, tmp_path / "web_disabled")
    inertia = {"X-Inertia": "true"}

    async with AsyncTestClient(app=app) as client:
        health = (await client.get("/health")).json()
        assert health["status"] == "ok"
        assert health["voice_enabled"] is False
        assert health["voice_revision"] is None

        coll_resp = await client.get("/dialogue/collections/quest:1000", headers=inertia)
        assert coll_resp.status_code == 200
        coll_props = coll_resp.json()["props"]
        assert coll_props["voice_config"] is None
        assert coll_props["voice_audio"] == {}

        conv_resp = await client.get("/dialogue/conversations/talk:10001", headers=inertia)
        assert conv_resp.status_code == 200
        conv_props = conv_resp.json()["props"]
        assert conv_props["voice_config"] is None
        assert conv_props["voice_audio"] == {}

        for method in ("GET", "HEAD"):
            voice_404 = await client.request(method, "/_voice/zh-cn/vo_aq/foo.m4a")
            assert voice_404.status_code == 404
            assert voice_404.headers.get("cache-control") == "no-store"
            assert voice_404.headers.get("x-robots-tag") == "noindex, nofollow"
            assert "text/plain" in voice_404.headers["content-type"]
            if method == "HEAD":
                assert voice_404.content == b""


@pytest.mark.anyio
async def test_local_voice_serving_range_head_security_and_hydration(tmp_path: Path) -> None:
    bundle_dir = _build_voice_dialogue_bundle(tmp_path / "bundle")
    voice_dir = tmp_path / "voice_dir"
    (voice_dir / "zh-cn" / "vo_aq" / "vo_npc").mkdir(parents=True)
    (voice_dir / "en-us" / "vo_aq" / "vo_npc").mkdir(parents=True)
    (voice_dir / "zh-cn" / "vo_aq").mkdir(parents=True, exist_ok=True)
    (voice_dir / "zh-cn" / ".hidden").mkdir(parents=True)

    missing_idx_dir = tmp_path / "missing_idx_voice"
    missing_idx_dir.mkdir()
    with pytest.raises(FileNotFoundError, match=VOICE_INDEX_FILENAME):
        VoiceManager.from_local_dir(missing_idx_dir)

    sample_audio = bytes(range(256)) * 16
    large_audio = b"M4A-LARGE-CHUNK-" * 40_000
    space_audio = b"space-audio-bytes"
    apos_audio = b"apostrophe-audio-bytes"
    (voice_dir / "zh-cn" / "vo_aq" / "vo_npc" / "vo_lyaq001_6_changshun_01.m4a").write_bytes(
        sample_audio
    )
    (voice_dir / "en-us" / "vo_aq" / "vo_npc" / "vo_lyaq001_6_changshun_01.m4a").write_bytes(
        b"en-audio"
    )
    (voice_dir / "zh-cn" / "vo_aq" / "vo_large.m4a").write_bytes(large_audio)
    (voice_dir / "zh-cn" / "vo_aq" / "popcorn _01.m4a").write_bytes(space_audio)
    (voice_dir / "zh-cn" / "vo_aq" / "mu'izz_02.m4a").write_bytes(apos_audio)
    (voice_dir / "zh-cn" / ".fetched.tsv").write_text("secret\n", encoding="utf-8")
    (voice_dir / "zh-cn" / ".hidden.m4a").write_bytes(b"hidden")
    (voice_dir / "zh-cn" / ".hidden" / "inside.m4a").write_bytes(b"hidden-dir")
    (voice_dir / "zh-cn" / "vo_aq" / "notes.txt").write_text("not-audio", encoding="utf-8")

    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside_file = outside_dir / "secret.m4a"
    outside_file.write_bytes(b"outside-secret")
    (voice_dir / "zh-cn" / "vo_aq" / "escape_file.m4a").symlink_to(outside_file)
    (voice_dir / "zh-cn" / "escape_dir").symlink_to(outside_dir)
    (voice_dir / "zh-cn" / "vo_aq" / "cross_lang.m4a").symlink_to(
        voice_dir / "en-us" / "vo_aq" / "vo_npc" / "vo_lyaq001_6_changshun_01.m4a"
    )
    (voice_dir / "zh-cn" / "vo_aq" / "to_hidden.m4a").symlink_to(
        voice_dir / "zh-cn" / ".hidden.m4a"
    )

    index_bytes = _make_voice_index_bytes(
        [
            ("vo_aq/vo_npc/vo_lyaq001_6_changshun_01", "7.3", "7.3"),
            ("vo_aq/vo_npc/vo_lyaq001_6_changshun_02a", "7.3", "7.3"),
            ("vo_aq/vo_npc/vo_lyaq001_6_changshun_02b", "7.3", ""),
            ("vo_aq/vo_npc/vo_unattached_01", "7.3", "7.3"),
            ("vo_aq/vo_npc/vo_redacted_subquest", "7.3", "7.3"),
            ("vo_aq/vo_npc/vo_redacted_unattached", "7.3", ""),
            ("vo_eq/vo_anecdote_01", "7.3", "7.3"),
            ("vo_eq/vo_redacted_anecdote", "7.3", ""),
            ("vo_freetalk/vo_lisa_cn_only", "5.0", ""),
            ("vo_freetalk/vo_pool_page2", "7.3", "7.3"),
            ("vo_freetalk/vo_redacted_pool_p1", "7.3", ""),
            ("vo_freetalk/vo_redacted_pool_p2", "", "7.3"),
        ],
        revision="localrev0001",
    )
    (voice_dir / VOICE_INDEX_FILENAME).write_bytes(index_bytes)

    app = _build_voice_app(bundle_dir, tmp_path / "web_local", voice_dir=voice_dir)
    inertia = {"X-Inertia": "true"}

    async with AsyncTestClient(app=app) as client:
        health = (await client.get("/health")).json()
        assert health["voice_enabled"] is True
        assert health["voice_revision"] == "localrev0001"

        audio_url = "/_voice/zh-cn/vo_aq/vo_npc/vo_lyaq001_6_changshun_01.m4a"
        full_resp = await client.get(
            audio_url,
            params={"v": "7.3"},
            headers={"Accept-Encoding": "gzip"},
        )
        assert full_resp.status_code == 200
        assert full_resp.content == sample_audio
        assert full_resp.headers["content-type"] == "audio/mp4"
        assert full_resp.headers["accept-ranges"] == "bytes"
        assert full_resp.headers["content-length"] == str(len(sample_audio))
        assert full_resp.headers["cache-control"] == "public, max-age=31536000, immutable"
        assert full_resp.headers["x-robots-tag"] == "noindex, nofollow"
        assert full_resp.headers["access-control-allow-origin"] == "*"
        assert "Content-Range" in full_resp.headers["access-control-expose-headers"]
        assert full_resp.headers.get("content-encoding") is None
        etag = full_resp.headers["etag"]
        assert etag

        no_v_resp = await client.get(audio_url)
        assert no_v_resp.status_code == 200
        assert no_v_resp.headers["cache-control"] == "no-cache"

        not_mod = await client.get(audio_url, headers={"If-None-Match": etag})
        assert not_mod.status_code == 304
        assert not_mod.content == b""

        head_resp = await client.head(audio_url, params={"v": "7.3"})
        assert head_resp.status_code == 200
        assert head_resp.content == b""
        assert head_resp.headers["content-length"] == str(len(sample_audio))
        assert head_resp.headers["etag"] == etag
        assert head_resp.headers["accept-ranges"] == "bytes"

        head_range = await client.head(audio_url, headers={"Range": "bytes=0-15"})
        assert head_range.status_code == 206
        assert head_range.content == b""
        assert head_range.headers["content-length"] == "16"
        assert head_range.headers["content-range"] == f"bytes 0-15/{len(sample_audio)}"

        r_single = await client.get(audio_url, headers={"Range": "bytes=4-19"})
        assert r_single.status_code == 206
        assert r_single.headers["content-range"] == f"bytes 4-19/{len(sample_audio)}"
        assert r_single.headers["content-length"] == "16"
        assert r_single.content == sample_audio[4:20]

        r_open = await client.get(audio_url, headers={"Range": f"bytes={len(sample_audio) - 12}-"})
        assert r_open.status_code == 206
        assert r_open.content == sample_audio[-12:]

        r_suffix = await client.get(audio_url, headers={"Range": "bytes=-24"})
        assert r_suffix.status_code == 206
        assert r_suffix.headers["content-range"] == (
            f"bytes {len(sample_audio) - 24}-{len(sample_audio) - 1}/{len(sample_audio)}"
        )
        assert r_suffix.content == sample_audio[-24:]

        r_if_range_miss = await client.get(
            audio_url,
            headers={"Range": "bytes=0-15", "If-Range": '"stale-etag"'},
        )
        assert r_if_range_miss.status_code == 200
        assert r_if_range_miss.content == sample_audio

        for bad_range in ("bytes=999999-", "bytes=20-10", "bytes=-0", "bytes=bad-range"):
            r_416 = await client.get(audio_url, headers={"Range": bad_range})
            assert r_416.status_code == 416, bad_range
            assert r_416.headers["content-range"] == f"bytes */{len(sample_audio)}"
            assert r_416.headers["x-robots-tag"] == "noindex, nofollow"

        large_full = await client.get("/_voice/zh-cn/vo_aq/vo_large.m4a")
        assert large_full.status_code == 200
        assert large_full.headers["content-length"] == str(len(large_audio))
        assert large_full.content == large_audio

        large_part = await client.get(
            "/_voice/zh-cn/vo_aq/vo_large.m4a",
            headers={"Range": "bytes=1000-70999"},
        )
        assert large_part.status_code == 206
        assert large_part.headers["content-length"] == "70000"
        assert large_part.content == large_audio[1000:71000]

        sp_resp = await client.get("/_voice/zh-cn/vo_aq/popcorn%20_01.m4a")
        assert sp_resp.status_code == 200 and sp_resp.content == space_audio

        ap_resp = await client.get("/_voice/zh-cn/vo_aq/mu'izz_02.m4a")
        assert ap_resp.status_code == 200 and ap_resp.content == apos_audio

        assert (await client.post(audio_url)).status_code == 405

        for forbidden_path in (
            "/_voice/zh-cn/%2e%2e/outside/secret.m4a",
            "/_voice/zh-cn/vo_aq/%2e%2e/%2e%2e/outside/secret.m4a",
            "/_voice/zh-cn/.fetched.tsv",
            "/_voice/zh-cn/.hidden.m4a",
            "/_voice/zh-cn/.hidden/inside.m4a",
            "/_voice/zh-cn/vo_aq/notes.txt",
            "/_voice/zh-cn/voice-index.tsv.zst",
            "/_voice/fr-fr/vo_aq/vo_npc/vo_lyaq001_6_changshun_01.m4a",
            "/_voice/zh-cn/vo_aq%5cvo_npc%5cvo_lyaq001_6_changshun_01.m4a",
            "/_voice/zh-cn/vo_aq/escape_file.m4a",
            "/_voice/zh-cn/escape_dir/secret.m4a",
            "/_voice/zh-cn/vo_aq/cross_lang.m4a",
            "/_voice/zh-cn/vo_aq/to_hidden.m4a",
        ):
            blocked = await client.get(forbidden_path)
            assert blocked.status_code == 404, forbidden_path
            assert blocked.headers["x-robots-tag"] == "noindex, nofollow"
            assert "NotFound" not in blocked.text

        expected_cfg = {
            "base_url": "/_voice",
            "ext": ".m4a",
            "mime_type": "audio/mp4",
            "languages": ["zh-cn", "en-us"],
        }

        quest_props = (
            await client.get("/dialogue/collections/quest:1000", headers=inertia)
        ).json()["props"]
        assert quest_props["voice_config"] == expected_cfg
        assert quest_props["voice_audio"] == {
            "vo_aq/vo_npc/vo_lyaq001_6_changshun_01": {"zh-cn": "7.3", "en-us": "7.3"},
            "vo_aq/vo_npc/vo_lyaq001_6_changshun_02a": {"zh-cn": "7.3", "en-us": "7.3"},
            "vo_aq/vo_npc/vo_lyaq001_6_changshun_02b": {"zh-cn": "7.3"},
            "vo_aq/vo_npc/vo_unattached_01": {"zh-cn": "7.3", "en-us": "7.3"},
            "vo_aq/vo_npc/vo_redacted_subquest": {"zh-cn": "7.3", "en-us": "7.3"},
            "vo_aq/vo_npc/vo_redacted_unattached": {"zh-cn": "7.3"},
        }
        assert "vo_aq/vo_npc/vo_missing_beta_only" not in quest_props["voice_audio"]
        assert "vo_eq/vo_anecdote_01" not in quest_props["voice_audio"]

        flat_props = (await client.get("/dialogue/collections/anecdote:1", headers=inertia)).json()[
            "props"
        ]
        assert flat_props["voice_config"] == expected_cfg
        assert flat_props["voice_audio"] == {
            "vo_eq/vo_anecdote_01": {"zh-cn": "7.3", "en-us": "7.3"},
            "vo_eq/vo_redacted_anecdote": {"zh-cn": "7.3"},
        }

        pool_p1 = (
            await client.get(
                "/dialogue/collections/talk_type:FREE",
                params={"limit": "1", "page": "1"},
                headers=inertia,
            )
        ).json()["props"]
        assert pool_p1["voice_audio"] == {"vo_freetalk/vo_lisa_cn_only": {"zh-cn": "5.0"}}

        pool_win = (
            await client.get(
                "/dialogue/collections/talk_type:FREE",
                params={"node": "30002001", "radius": "0"},
                headers=inertia,
            )
        ).json()["props"]
        assert pool_win["pool_window"] is not None
        assert pool_win["voice_audio"] == {
            "vo_freetalk/vo_pool_page2": {"zh-cn": "7.3", "en-us": "7.3"}
        }

        redacted_p1 = (
            await client.get(
                "/dialogue/collections/talk_type:FREE",
                params={"view": "redacted", "limit": "1", "page": "1"},
                headers=inertia,
            )
        ).json()["props"]
        assert redacted_p1["redacted_page"] is not None
        assert redacted_p1["voice_audio"] == {"vo_freetalk/vo_redacted_pool_p1": {"zh-cn": "7.3"}}

        redacted_p2 = (
            await client.get(
                "/dialogue/collections/talk_type:FREE",
                params={"view": "redacted", "limit": "1", "page": "2"},
                headers=inertia,
            )
        ).json()["props"]
        assert redacted_p2["voice_audio"] == {"vo_freetalk/vo_redacted_pool_p2": {"en-us": "7.3"}}

        conv_props = (
            await client.get("/dialogue/conversations/talk:10001", headers=inertia)
        ).json()["props"]
        assert conv_props["voice_config"] == expected_cfg
        assert conv_props["voice_audio"] == {
            "vo_aq/vo_npc/vo_lyaq001_6_changshun_01": {"zh-cn": "7.3", "en-us": "7.3"},
            "vo_aq/vo_npc/vo_lyaq001_6_changshun_02a": {"zh-cn": "7.3", "en-us": "7.3"},
            "vo_aq/vo_npc/vo_lyaq001_6_changshun_02b": {"zh-cn": "7.3"},
        }


@pytest.mark.anyio
async def test_remote_voice_fallback_refresh_etag_304_and_cache_invalidation(
    tmp_path: Path,
) -> None:
    bundle_dir = _build_voice_dialogue_bundle(tmp_path / "bundle")
    rev1_bytes = _make_voice_index_bytes(
        [("vo_aq/vo_npc/vo_lyaq001_6_changshun_01", "7.3", "")],
        revision="remoterev001",
    )
    rev2_bytes = _make_voice_index_bytes(
        [
            ("vo_aq/vo_npc/vo_lyaq001_6_changshun_01", "7.4", "7.4"),
            ("vo_aq/vo_npc/vo_lyaq001_6_changshun_02a", "7.4", "7.4"),
        ],
        revision="remoterev002",
    )
    server_state = _RemoteServerState(status_code=503, payload=rev1_bytes, etag='"etag-1"')
    inertia = {"X-Inertia": "true"}

    with _remote_voice_server(server_state) as base_url:
        app = _build_voice_app(
            bundle_dir,
            tmp_path / "web_remote",
            voice_url=base_url,
            voice_refresh_seconds=0,
        )
        async with AsyncTestClient(app=app) as client:
            health_down = (await client.get("/health")).json()
            assert health_down["status"] == "ok"
            assert health_down["voice_enabled"] is False
            assert health_down["voice_revision"] is None

            page_down = (
                await client.get("/dialogue/conversations/talk:10001", headers=inertia)
            ).json()["props"]
            assert page_down["voice_config"] is None
            assert page_down["voice_audio"] == {}

            assert (await client.get("/_voice/zh-cn/vo_aq/foo.m4a")).status_code == 404

            runtime = app.state.web_runtime
            assert isinstance(runtime, WebRuntime)
            assert runtime.voice is not None
            assert runtime.voice.should_poll is False

            server_state.status_code = 200
            load_res = runtime.voice.refresh_once()
            assert load_res.status == "loaded"
            assert load_res.revision == "remoterev001"
            assert load_res.etag == '"etag-1"'

            health_r1 = (await client.get("/health")).json()
            assert health_r1["voice_enabled"] is True
            assert health_r1["voice_revision"] == "remoterev001"

            page_r1 = (
                await client.get("/dialogue/conversations/talk:10001", headers=inertia)
            ).json()["props"]
            assert page_r1["voice_config"] == {
                "base_url": base_url,
                "ext": ".m4a",
                "mime_type": "audio/mp4",
                "languages": ["zh-cn", "en-us"],
            }
            assert page_r1["voice_audio"] == {
                "vo_aq/vo_npc/vo_lyaq001_6_changshun_01": {"zh-cn": "7.3"}
            }

            not_mod_res = runtime.voice.refresh_once()
            assert not_mod_res.status == "not_modified"
            assert not_mod_res.revision == "remoterev001"
            assert server_state.requests[-1] == (f"/{VOICE_INDEX_FILENAME}", '"etag-1"')

            server_state.status_code = 500
            err_res = runtime.voice.refresh_once()
            assert err_res.status == "error"
            assert runtime.voice_revision == "remoterev001"

            server_state.status_code = 200
            server_state.payload = rev2_bytes
            server_state.etag = '"etag-2"'
            upd_res = runtime.voice.refresh_once()
            assert upd_res.status == "updated"
            assert upd_res.revision == "remoterev002"
            assert upd_res.etag == '"etag-2"'

            health_r2 = (await client.get("/health")).json()
            assert health_r2["voice_enabled"] is True
            assert health_r2["voice_revision"] == "remoterev002"

            page_r2 = (
                await client.get("/dialogue/conversations/talk:10001", headers=inertia)
            ).json()["props"]
            assert page_r2["voice_audio"] == {
                "vo_aq/vo_npc/vo_lyaq001_6_changshun_01": {"zh-cn": "7.4", "en-us": "7.4"},
                "vo_aq/vo_npc/vo_lyaq001_6_changshun_02a": {"zh-cn": "7.4", "en-us": "7.4"},
            }

            coll_r2 = (
                await client.get("/dialogue/collections/quest:1000", headers=inertia)
            ).json()["props"]
            assert coll_r2["voice_audio"] == {
                "vo_aq/vo_npc/vo_lyaq001_6_changshun_01": {"zh-cn": "7.4", "en-us": "7.4"},
                "vo_aq/vo_npc/vo_lyaq001_6_changshun_02a": {"zh-cn": "7.4", "en-us": "7.4"},
            }


@pytest.mark.anyio
async def test_remote_voice_background_retry_backoff_and_recovery() -> None:
    rev_bytes = _make_voice_index_bytes(
        [("vo_aq/vo_npc/vo_lyaq001_6_changshun_01", "7.3", "7.3")],
        revision="bgrev001",
    )
    server_state = _RemoteServerState(status_code=503, payload=rev_bytes, etag='"bg-1"')

    with _remote_voice_server(server_state) as base_url:
        manager = VoiceManager.for_remote_url(
            base_url,
            refresh_seconds=1,
            fetch_timeout=2.0,
            initial_retry_seconds=0.02,
            max_retry_seconds=0.05,
        )
        assert manager.should_poll is True
        assert manager.refresh_once().status == "error"
        assert manager.enabled is False

        async with anyio.create_task_group() as task_group:
            task_group.start_soon(manager.run_refresh_loop)
            await anyio.sleep(0.06)
            assert len(server_state.requests) >= 2
            server_state.status_code = 200
            for _ in range(40):
                if manager.enabled:
                    break
                await anyio.sleep(0.02)
            task_group.cancel_scope.cancel()

        assert manager.enabled is True
        assert manager.revision == "bgrev001"
