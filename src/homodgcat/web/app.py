from __future__ import annotations

import html
import json
import re
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from typing import override
from urllib.parse import quote

import markupsafe
from litestar import Litestar, MediaType, Request, Response
from litestar.config.compression import CompressionConfig
from litestar.datastructures import MutableScopeHeaders, State
from litestar.enums import ScopeType
from litestar.exceptions import MethodNotAllowedException, NotFoundException
from litestar.middleware import ASGIMiddleware
from litestar.plugins.jinja import JinjaTemplateEngine
from litestar.response import Template
from litestar.template.config import TemplateConfig
from litestar.types import ASGIApp, Message, Receive, Scope, Send
from litestar_granian import GranianPlugin
from litestar_vite import InertiaConfig, PathConfig, RuntimeConfig, ViteConfig, VitePlugin
from litestar_vite.inertia import InertiaResponse
from litestar_vite.inertia.helpers import build_once_props_metadata
from litestar_vite.inertia.plugin import InertiaPlugin
from litestar_vite.inertia.request import InertiaDetails
from litestar_vite.inertia.types import PageProps

from homodgcat.core.types import LOCALES
from homodgcat.web import codec, controllers
from homodgcat.web import models as wm
from homodgcat.web.logging import build_logging_config
from homodgcat.web.settings import WebSettings, load_web_settings
from homodgcat.web.state import RUNTIME_STATE_KEY, WebRuntime, build_runtime_lifespan

_ONCE_META = build_once_props_metadata(("bundle", "supported_locales", "versions"))
_SECTIONS: tuple[wm.NotFoundSection, ...] = ("excel", "text", "dialogue", "changelog")
_SAFE_CHARS = "/:@!$&'()*+,;=-._~"
_STATIC_ROOT_CC = "public, max-age=604800, stale-while-revalidate=86400"
_PAGE_404_CC = "public, max-age=300"
_I18N_MANIFEST_KEYS = (("en", "src/i18n/en.json"), ("zh-Hans", "src/i18n/zh-Hans.json"))
_FALLBACK_404_HTML = (
    '<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8" />'
    '<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />'
    '<link rel="icon" href="{pfx}/favicon.ico" sizes="16x16 24x24 32x32 48x48" />'
    '<link rel="icon" type="image/png" sizes="192x192" href="{pfx}/favicon.png" />'
    '<link rel="apple-touch-icon" sizes="180x180" href="{pfx}/apple-touch-icon.png" />'
    '<meta name="color-scheme" content="light dark" /><title>404 — {title}</title></head>'
    "<body><main><h1>404 — Page not found</h1><p>{detail}</p>"
    '<p><a href="/">Home</a></p></main></body></html>\n'
)


def _norm_path(path: str) -> str:
    return "/" + path.lstrip("/") if path else "/"


def _is_static_path(path: str, pfx: str | None) -> bool:
    if path in {"/favicon.ico", "/static"} or path.startswith("/static/"):
        return True
    return pfx is not None and (path == pfx.rstrip("/") or path.startswith(pfx))


def _is_hashed_asset_path(path: str, pfx: str | None) -> bool:
    if path.startswith("/static/assets/"):
        return True
    return pfx is not None and path.startswith(f"{pfx}assets/")


def _no_store(*, robots: bool = True, **extra: str) -> dict[str, str]:
    base = {"Cache-Control": "no-store", **extra}
    return base | {"X-Robots-Tag": "noindex, nofollow"} if robots else base


class ResponseHeadersMiddleware(ASGIMiddleware):
    scopes = (ScopeType.HTTP,)

    def __init__(self, asset_prefix: str | None) -> None:
        self.asset_prefix = asset_prefix

    @override
    async def handle(self, scope: Scope, receive: Receive, send: Send, next_app: ASGIApp) -> None:
        path, pfx = _norm_path(str(scope.get("path", ""))), self.asset_prefix
        bypass = (path == "/" and not scope.get("query_string")) or path in {
            "/robots.txt",
            "/favicon.ico",
        }
        if not bypass and pfx is not None:
            bypass = path.startswith(pfx)
        is_static = _is_static_path(path, pfx)
        is_unhashed_static = is_static and not _is_hashed_asset_path(path, pfx)

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                h = MutableScopeHeaders.from_message(message=message)
                status = message["status"]
                if not bypass:
                    h.setdefault("X-Robots-Tag", "noindex, nofollow")
                if is_unhashed_static and status in {200, 304}:
                    h.setdefault("Cache-Control", _STATIC_ROOT_CC)
                if status == 404:
                    h.setdefault("Cache-Control", "no-store")
                    ct, cl = h.get("content-type", "").lower(), h.get("content-length")
                    if is_static and ct.startswith("application/json") and cl == "0":
                        h["Content-Type"] = "text/plain; charset=utf-8"
                if (vary := h.getall("vary", [])) and (len(vary) > 1 or "," in vary[0]):
                    seen: dict[str, str] = {}
                    for tok in (p.strip() for v in vary for p in v.split(",") if p.strip()):
                        seen.setdefault(tok.lower(), tok)
                    if seen:
                        h["Vary"] = ", ".join(seen.values())
            await send(message)

        await next_app(scope, receive, send_wrapper)


def _manifest_for_context(ctx: Mapping[str, object]) -> Mapping[str, object]:
    req = ctx.get("request")
    if not isinstance(req, Request):
        return {}
    with suppress(KeyError):
        vite = req.app.plugins.get(VitePlugin)
        if vite.config.is_dev_mode:
            return {}
        raw = vite.asset_loader.manifest
        if isinstance(raw, Mapping):
            return raw
    return {}


def _component_for_context(ctx: Mapping[str, object]) -> str | None:
    req = ctx.get("request")
    if not isinstance(req, Request):
        return None
    meta = req.state.get("page_meta")
    if isinstance(meta, Mapping) and meta.get("not_found"):
        return "NotFound"
    return InertiaDetails(req).route_component


def _collect_preload_files(
    manifest: Mapping[str, object], start_keys: Sequence[str], *, skip_files: set[str]
) -> list[str]:
    visited: set[str] = set()
    files: list[str] = []
    seen_files: set[str] = set(skip_files)

    def _visit(key: str) -> None:
        if key in visited:
            return
        visited.add(key)
        entry = manifest.get(key)
        if not isinstance(entry, Mapping):
            return
        fp = entry.get("file")
        if isinstance(fp, str) and fp and not fp.endswith(".css") and fp not in seen_files:
            seen_files.add(fp)
            files.append(fp)
        imports = entry.get("imports")
        if isinstance(imports, list):
            for imp in imports:
                if isinstance(imp, str):
                    _visit(imp)

    for root_key in start_keys:
        _visit(root_key)
    return files


def _render_modulepreloads(ctx: Mapping[str, object], pfx: str) -> markupsafe.Markup:
    manifest = _manifest_for_context(ctx)
    if not manifest:
        return markupsafe.Markup("")
    main_entry = manifest.get("src/main.ts")
    main_file = (
        fp
        if isinstance(main_entry, Mapping) and isinstance(fp := main_entry.get("file"), str)
        else ""
    )
    main_imports = (
        [i for i in imps if isinstance(i, str)]
        if isinstance(main_entry, Mapping) and isinstance(imps := main_entry.get("imports"), list)
        else []
    )
    skip = (
        set(_collect_preload_files(manifest, main_imports, skip_files={main_file})) - {main_file}
        if main_imports
        else set()
    )
    comp = _component_for_context(ctx)
    roots = ["src/main.ts", f"src/pages/{comp}.svelte"] if comp else ["src/main.ts"]
    files = _collect_preload_files(manifest, roots, skip_files=skip)
    tags = [
        f'<link rel="modulepreload" crossorigin href="{html.escape(url, quote=True)}" />'
        for fp in files
        for url in (f"{pfx}/{fp.lstrip('/')}",)
    ]
    return markupsafe.Markup("\n    ".join(tags))


def _render_i18n_preload_json(ctx: Mapping[str, object], pfx: str) -> markupsafe.Markup:
    manifest = _manifest_for_context(ctx)
    if not manifest:
        return markupsafe.Markup("")
    urls: dict[str, str] = {}
    for lang, key in _I18N_MANIFEST_KEYS:
        entry = manifest.get(key)
        if isinstance(entry, Mapping) and isinstance(fp := entry.get("file"), str) and fp:
            urls[lang] = f"{pfx}/{fp.lstrip('/')}"
    if not urls:
        return markupsafe.Markup("")
    raw = json.dumps(urls, separators=(",", ":"))
    safe = raw.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return markupsafe.Markup(safe)


def _build_jinja_callback(asset_url: str) -> Callable[[JinjaTemplateEngine], None]:
    pfx = asset_url.rstrip("/")

    def _configure(engine: JinjaTemplateEngine) -> None:
        reg = engine.register_template_callable
        for name, val in (
            ("default_site_title", wm.DEFAULT_SITE_TITLE),
            ("default_site_description", wm.DEFAULT_SITE_DESCRIPTION),
            ("github_repo_url", wm.GITHUB_REPO_URL),
            ("bundle_download_url", wm.BUNDLE_DOWNLOAD_URL),
        ):
            reg(name, lambda _ctx, v=val: v)
        reg("static_asset_url", lambda _ctx, p: f"{pfx}/{str(p).lstrip('/')}")
        reg("vite_modulepreloads", lambda ctx: _render_modulepreloads(ctx, pfx))
        reg("vite_i18n_preload_json", lambda ctx: _render_i18n_preload_json(ctx, pfx))

    return _configure


def build_vite_config(settings: WebSettings, *, enabled: bool | None = None) -> ViteConfig:
    s = settings
    return ViteConfig(
        mode="template",
        enabled=True if enabled is None else enabled,
        dev_mode=s.dev_mode,
        paths=PathConfig(
            root=s.web_root,
            resource_dir="src",
            bundle_dir=s.bundle_output_dir,
            static_dir="public",
            asset_url=s.asset_url,
        ),
        runtime=RuntimeConfig(
            port=s.vite_port,
            proxy_mode="vite" if s.dev_mode else None,
            executor="pnpm",
            start_dev_server=s.dev_mode,
            health_check=False,
            set_environment=s.vite_set_environment,
            set_static_folders=True,
            trusted_proxies=s.trusted_proxies,
        ),
        inertia=InertiaConfig(root_template="base.html.j2", use_script_element=True),
        types=None,
    )


def _safe_inertia_url(request: Request[object, object, State]) -> str:
    raw_p, raw_q = request.scope.get("raw_path"), request.scope.get("query_string")
    if isinstance(raw_p, (bytes, bytearray)) and raw_p:
        p = bytes(raw_p).split(b"?", 1)[0].decode("utf-8", "replace")
        safe_path = quote(_norm_path(p), safe=f"{_SAFE_CHARS}%")
    else:
        safe_path = quote(_norm_path(request.url.path), safe=_SAFE_CHARS)
    if isinstance(raw_q, (bytes, bytearray)) and raw_q:
        q = bytes(raw_q).decode("utf-8", "replace")
    else:
        q = request.url.query
    return f"{safe_path}?{q}" if q else safe_path


def _prefers_json(accept: str) -> bool:
    scores: dict[str, float] = {}
    for item in accept.split(","):
        parts = item.split(";")
        if (media := parts[0].strip().lower()) in {"application/json", "text/html", "text/*"}:
            q = codec.parse_q_value(parts[1:])
            scores[media] = max(scores.get(media, q), q)
    if (json_q := scores.get("application/json")) is None or json_q <= 0.0:
        return False
    other = scores["text/html"] if "text/html" in scores else scores.get("text/*")
    return True if other is None else json_q > other


def _handle_method_not_allowed(
    request: Request[object, object, State], exc: MethodNotAllowedException
) -> Response[object]:
    hdrs = {"Allow" if k.lower() == "allow" else k: v for k, v in (exc.headers or {}).items()}
    detail = exc.detail or "Method Not Allowed"
    body: object = b"" if request.method == "HEAD" else {"status_code": 405, "detail": detail}
    return Response(body, status_code=405, media_type=MediaType.JSON, headers=hdrs | _no_store())


def _handle_not_found(
    request: Request[object, object, State],
    exc: NotFoundException,
    esc_pfx: str,
    asset_prefix: str | None,
) -> Response[object] | Template:
    detail, is_head = exc.detail or "Not Found", request.method == "HEAD"
    path, is_inertia = _norm_path(request.url.path), request.headers.get("x-inertia") == "true"

    def _resp(body: object, media: MediaType, hdrs: dict[str, str]) -> Response[object]:
        return Response(b"" if is_head else body, status_code=404, media_type=media, headers=hdrs)

    acc = request.headers.get("accept", "")
    if path.startswith("/_internal/") or (not is_inertia and _prefers_json(acc)):
        return _resp({"status_code": 404, "detail": detail}, MediaType.JSON, _no_store())
    is_voice = path == "/_voice" or path.startswith("/_voice/")
    if is_voice or _is_static_path(path, asset_prefix):
        return _resp("404 Not Found", MediaType.TEXT, _no_store(robots=is_voice))
    rt, vite, inertia = request.app.state.get(RUNTIME_STATE_KEY), None, None
    with suppress(KeyError):
        vite, inertia = request.app.plugins.get(VitePlugin), request.app.plugins.get(InertiaPlugin)
    if not (isinstance(rt, WebRuntime) and vite and inertia):
        body = _FALLBACK_404_HTML.format(
            pfx=esc_pfx, title=html.escape(wm.DEFAULT_SITE_TITLE), detail=html.escape(detail)
        )
        return _resp(body, MediaType.HTML, _no_store())
    ver, url = vite.asset_loader.version_id, _safe_inertia_url(request)
    cli_ver = request.headers.get("x-inertia-version")
    stale = is_inertia and request.method == "GET" and cli_ver not in (None, ver)
    if stale and InertiaDetails(request).route_component is None:
        h409 = _no_store(Vary="X-Inertia") | {"X-Inertia-Location": url, "X-Inertia-Version": ver}
        return Response(b"", status_code=409, headers=h409)
    st, qp = (exc if isinstance(exc, wm.PageNotFoundError) else None), request.query_params
    hb, chs = rt.bundle_info.has_beta, qp.getall("channel", [])
    ch = st.channel if st and st.channel is not None else codec.parse_channel(chs, has_beta=hb)
    full = f"{path}?{request.url.query}" if request.url.query else path
    sec = next((s for s in _SECTIONS if path == f"/{s}" or path.startswith(f"/{s}/")), None)
    raw_skip = request.headers.get("x-inertia-except-once-props", "") if is_inertia else ""
    skip = {t.strip() for t in raw_skip.split(",") if t.strip()}
    rid = st.resource_id if st else None
    reason: wm.NotFoundReason = st.reason if st else "page"
    props: dict[str, object] = {
        "channel": ch,
        "locale": codec.parse_optional_locale(qp.get("locale")),
        "reason": reason,
        "requested_path": full if len(full) <= 256 else f"{full[:256]}…",
        "resource_id": rid if rid is None or len(rid) <= 128 else f"{rid[:128]}…",
        "requested_channel": st.requested_channel if st else None,
        "section": sec,
        "other_channel_match": st.other_channel_match if st else None,
    }
    b_info, locs, vers = rt.bundle_info, list(LOCALES), rt.versions
    once = (("bundle", b_info), ("supported_locales", locs), ("versions", vers))
    props |= {k: v for k, v in once if k not in skip}
    pp = PageProps("NotFound", url, ver, props, once_props=_ONCE_META)
    cc = _PAGE_404_CC if "x-inertia" not in request.headers and reason == "page" else "no-store"
    hdrs = {
        "Cache-Control": cc,
        "X-Robots-Tag": "noindex, nofollow",
        "Vary": "X-Inertia",
        "X-Inertia-Version": ver,
    }
    if is_inertia:
        return _resp(pp.to_dict(), MediaType.JSON, hdrs | {"X-Inertia": "true"})
    if is_head:
        return _resp(b"", MediaType.HTML, hdrs)
    wm.set_page_meta(request, title=f"404 — {wm.DEFAULT_SITE_TITLE}", not_found=True)
    ir = InertiaResponse({}, component="NotFound", status_code=404)
    ctx = ir.create_template_context(request, pp)
    tpl = inertia.config.root_template
    return Template(tpl, context=ctx, status_code=404, media_type=MediaType.HTML, headers=hdrs)


def _isolate_inertia_headers(response: Response[object]) -> Response[object]:
    if isinstance(response, InertiaResponse):
        response.headers.setdefault("Vary", "X-Inertia")
    return response


def create_app(settings: WebSettings | None = None, *, enable_vite: bool | None = None) -> Litestar:
    s = load_web_settings() if settings is None else settings
    pfx = controllers.normalize_robots_asset_prefix(s.asset_url)
    esc_pfx = html.escape(s.asset_url.rstrip("/"))
    excl = rf"^{re.escape(pfx)}.*\.(?:png|ico)$" if pfx else r"^/static/.*\.(?:png|ico)$"
    ex = [r"^/favicon\.ico$", r"^/_internal/excel/", r"^/_voice/", excl]
    vp = VitePlugin(config=build_vite_config(s, enabled=enable_vite))
    tpl_dir, cb = s.web_root / "templates", _build_jinja_callback(s.asset_url)
    return Litestar(
        route_handlers=controllers.get_route_handlers(include_voice=s.voice_dir is not None),
        exception_handlers={
            NotFoundException: lambda req, exc: _handle_not_found(req, exc, esc_pfx, pfx),
            MethodNotAllowedException: _handle_method_not_allowed,
        },
        lifespan=[build_runtime_lifespan(s, sync_types=s.dev_mode and enable_vite is not False)],
        middleware=[ResponseHeadersMiddleware(pfx)],
        after_request=_isolate_inertia_headers,
        compression_config=CompressionConfig(
            backend="gzip", minimum_size=1024, gzip_compress_level=5, exclude=ex
        ),
        plugins=[vp, GranianPlugin(static="auto")],
        template_config=TemplateConfig(
            directory=tpl_dir, engine=JinjaTemplateEngine, engine_callback=cb
        ),
        openapi_config=None,
        logging_config=build_logging_config(level=s.log_level, json_logs=s.log_json),
        debug=s.debug,
    )
