from __future__ import annotations

import functools
import http.server
import threading
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Protocol, override

import msgspec
from litestar import Litestar

from homodgcat.core.types import Channel
from homodgcat.web.app import create_app
from homodgcat.web.settings import WebSettings

type StrMap = Mapping[str, str] | None

WEB_ROOT = Path(__file__).resolve().parent.parent / "web"
INERTIA_HEADERS: dict[str, str] = {"X-Inertia": "true"}
UNSET: object = object()
_FAV = (
    ("favicon.ico", b"\x00\x00\x01\x00ico-stub"),
    ("favicon.png", b"\x89PNG\r\n\x1a\npng-stub"),
    ("apple-touch-icon.png", b"\x89PNG\r\n\x1a\napple-stub"),
)
_MANIFEST = (
    '{"src/main.ts":{"file":"assets/main-test1234.js","css":["assets/main-test1234.css"],'
    '"isEntry":true,"src":"src/main.ts"}}'
)
_APP_K = (
    "bundle_dir web_root bundle_output_dir asset_url dev_mode debug log_json "
    "cache_max_entries voice_refresh_seconds"
)


class ResponseLike(Protocol):
    @property
    def status_code(self) -> int: ...
    @property
    def headers(self) -> Mapping[str, str]: ...
    def json(self) -> object: ...


class GetClient[R: ResponseLike](Protocol):
    async def get(self, url: str, *, params: StrMap = None, headers: StrMap = None) -> R: ...


def make_stub_web_env(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "web"
    tpl, pub, assets = root / "templates", root / "public", root / "dist"
    for d in (tpl, pub, assets / "assets"):
        d.mkdir(parents=True, exist_ok=True)
    for target in (pub, assets):
        for name, body in _FAV:
            (target / name).write_bytes(body)
    base = (WEB_ROOT / "templates/base.html.j2").read_text(encoding="utf-8")
    (tpl / "base.html.j2").write_text(base, encoding="utf-8")
    (assets / "assets/main-test1234.js").write_text("console.log('ok');", encoding="utf-8")
    (assets / "assets/main-test1234.css").write_text("body {}", encoding="utf-8")
    (assets / "manifest.json").write_text(_MANIFEST, encoding="utf-8")
    return root, assets


def build_test_app(bundle_dir: Path, tmp_path: Path, **kw: object) -> Litestar:
    root, assets = make_stub_web_env(tmp_path)
    vals = (bundle_dir, root, assets, "/static/", False, False, False, 64, 0)
    cfg = msgspec.convert(dict(zip(_APP_K.split(), vals, strict=True)) | kw, WebSettings)
    return create_app(settings=cfg, enable_vite=True)


def other_match(ch: Channel, ver: str, url: str, *, is_diff: bool = False) -> dict[str, object]:
    return {"channel": ch, "version": ver, "url": url, "is_diff": is_diff}


async def get_inertia[R: ResponseLike](
    client: GetClient[R],
    path: str,
    *,
    params: StrMap = None,
    headers: StrMap = None,
    status: int = 200,
    component: str | None = None,
) -> R:
    hdrs = {**INERTIA_HEADERS, **headers} if headers else INERTIA_HEADERS
    resp = await client.get(path, params=params, headers=hdrs)
    assert resp.status_code == status and resp.headers.get("x-inertia") == "true"
    if component is not None:
        body = resp.json()
        assert isinstance(body, dict) and body["component"] == component
    return resp


async def assert_inertia_404[R: ResponseLike](
    client: GetClient[R],
    path: str,
    *,
    params: StrMap = None,
    headers: StrMap = None,
    other_channel_match: object = UNSET,
    **eq: object,
) -> R:
    r = await get_inertia(
        client, path, params=params, headers=headers, status=404, component="NotFound"
    )
    body = r.json()
    assert r.headers.get("cache-control") == "no-store"
    assert isinstance(body, dict) and isinstance(body["props"], dict)
    if other_channel_match is not UNSET:
        eq["other_channel_match"] = other_channel_match
    for k, exp in eq.items():
        if exp is not None or k == "other_channel_match":
            assert body["props"][k] == exp
    return r


@contextmanager
def serve_directory(directory: Path) -> Generator[tuple[str, list[str]]]:
    reqs: list[str] = []

    class _H(http.server.SimpleHTTPRequestHandler):
        @override
        def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
            _ = (code, size)

        @override
        def do_GET(self) -> None:
            reqs.append(self.path)
            super().do_GET()

    handler = functools.partial(_H, directory=str(directory))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        yield f"http://{srv.server_address[0]}:{srv.server_address[1]}", reqs
    finally:
        srv.shutdown()
        srv.server_close()
        th.join(timeout=5.0)
