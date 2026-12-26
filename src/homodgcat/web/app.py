from __future__ import annotations

import html
import re
from collections.abc import Callable
from typing import override
from urllib.parse import quote

from litestar import Litestar, MediaType, Request, Response
from litestar.config.compression import CompressionConfig
from litestar.datastructures import MutableScopeHeaders, State
from litestar.di import Provide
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
from homodgcat.web.state import (
    RUNTIME_STATE_KEY,
    WebRuntime,
    build_runtime_lifespan,
    provide_runtime,
)

type _Req = Request[object, object, State]

_ONCE_PROPS = ("bundle", "supported_locales", "versions")
_SECTIONS: tuple[wm.NotFoundSection, ...] = ("excel", "text", "dialogue", "changelog")
_FALLBACK_404_HTML = (
    '<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8" />'
    '<meta name="viewport" content="width=device-width, initial-scale=1.0" />'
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
    return (
        path in {"/favicon.ico", "/static"}
        or path.startswith("/static/")
        or (pfx is not None and (path == pfx.rstrip("/") or path.startswith(pfx)))
    )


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
        bypass = (
            (path == "/" and not scope.get("query_string"))
            or path in {"/robots.txt", "/favicon.ico"}
            or (pfx is not None and path.startswith(pfx))
        )
        is_static = _is_static_path(path, pfx)

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                h = MutableScopeHeaders.from_message(message=message)
                if not bypass:
                    h.setdefault("X-Robots-Tag", "noindex, nofollow")
                if message.get("status") == 404:
                    h.setdefault("Cache-Control", "no-store")
                    if (
                        is_static
                        and h.get("content-type", "").lower().startswith("application/json")
                        and h.get("content-length") == "0"
                    ):
                        h["Content-Type"] = "text/plain; charset=utf-8"
                if (vary := h.getall("vary", [])) and (len(vary) > 1 or "," in vary[0]):
                    seen: set[str] = set()
                    deduped = [
                        tok
                        for val in vary
                        for part in val.split(",")
                        if (tok := part.strip())
                        and (low := tok.lower()) not in seen
                        and seen.add(low) is None
                    ]
                    if deduped:
                        h["Vary"] = ", ".join(deduped)
            await send(message)

        await next_app(scope, receive, send_wrapper)


def _build_jinja_callback(asset_url: str) -> Callable[[JinjaTemplateEngine], None]:
    pfx = asset_url.rstrip("/")
    consts = (
        ("default_site_title", wm.DEFAULT_SITE_TITLE),
        ("default_site_description", wm.DEFAULT_SITE_DESCRIPTION),
        ("github_repo_url", wm.GITHUB_REPO_URL),
        ("bundle_download_url", wm.BUNDLE_DOWNLOAD_URL),
    )

    def _configure(engine: JinjaTemplateEngine) -> None:
        for name, val in consts:
            engine.register_template_callable(name, lambda _ctx, v=val: v)
        engine.register_template_callable(
            "static_asset_url", lambda _ctx, p: f"{pfx}/{str(p).lstrip('/')}"
        )

    return _configure


def build_vite_config(settings: WebSettings, *, enabled: bool | None = None) -> ViteConfig:
    return ViteConfig(
        mode="template",
        enabled=True if enabled is None else enabled,
        dev_mode=settings.dev_mode,
        paths=PathConfig(
            root=settings.web_root,
            resource_dir="src",
            bundle_dir=settings.bundle_output_dir,
            static_dir="public",
            asset_url=settings.asset_url,
        ),
        runtime=RuntimeConfig(
            port=settings.vite_port,
            proxy_mode="vite" if settings.dev_mode else None,
            executor="pnpm",
            start_dev_server=settings.dev_mode,
            health_check=False,
            set_environment=settings.vite_set_environment,
            set_static_folders=True,
            trusted_proxies=settings.trusted_proxies,
        ),
        inertia=InertiaConfig(root_template="base.html.j2", use_script_element=True),
        types=None,
    )


def _safe_inertia_url(request: _Req) -> str:
    raw_path, raw_q = request.scope.get("raw_path"), request.scope.get("query_string")
    has_raw = isinstance(raw_path, (bytes, bytearray)) and bool(raw_path)
    path = (
        bytes(raw_path).split(b"?", 1)[0].decode("utf-8", errors="replace")
        if has_raw and isinstance(raw_path, (bytes, bytearray))
        else request.url.path
    )
    safe_path = quote(
        _norm_path(path), safe="/:@!$&'()*+,;=-._~%" if has_raw else "/:@!$&'()*+,;=-._~"
    )
    q = (
        bytes(raw_q).decode("utf-8", errors="replace")
        if isinstance(raw_q, (bytes, bytearray)) and raw_q
        else request.url.query
    )
    return f"{safe_path}?{q}" if q else safe_path


def _trunc(value: str | None, limit: int) -> str | None:
    return value if value is None or len(value) <= limit else f"{value[:limit]}…"


def _prefers_json(accept: str) -> bool:
    scores: dict[str, float] = {}
    for item in accept.split(","):
        parts = item.split(";")
        if (media := parts[0].strip().lower()) in {"application/json", "text/html", "text/*"}:
            q = codec.parse_q_value(parts[1:])
            scores[media] = max(scores.get(media, q), q)
    if (json_q := scores.get("application/json")) is None or json_q <= 0.0:
        return False
    other = scores.get("text/html") if "text/html" in scores else scores.get("text/*")
    return True if other is None else json_q > other


def _handle_method_not_allowed(
    request: Request[object, object, State], exc: MethodNotAllowedException
) -> Response[object]:
    hdrs = {"Allow" if k.lower() == "allow" else k: v for k, v in (exc.headers or {}).items()}
    body: object = (
        b""
        if request.method == "HEAD"
        else {"status_code": 405, "detail": exc.detail or "Method Not Allowed"}
    )
    return Response(body, status_code=405, media_type=MediaType.JSON, headers=hdrs | _no_store())


def _build_not_found_handler(
    asset_url: str,
) -> Callable[[Request[object, object, State], NotFoundException], Response[object] | Template]:
    esc_pfx = html.escape(asset_url.rstrip("/"))
    asset_prefix = controllers.normalize_robots_asset_prefix(asset_url)

    def _handle(
        request: Request[object, object, State], exc: NotFoundException
    ) -> Response[object] | Template:
        detail, is_head = exc.detail or "Not Found", request.method == "HEAD"
        path, is_inertia = _norm_path(request.url.path), request.headers.get("x-inertia") == "true"

        def _resp(body: object, media: MediaType, hdrs: dict[str, str]) -> Response[object]:
            return Response(
                b"" if is_head else body, status_code=404, media_type=media, headers=hdrs
            )

        if path.startswith("/_internal/") or (
            not is_inertia and _prefers_json(request.headers.get("accept", ""))
        ):
            return _resp({"status_code": 404, "detail": detail}, MediaType.JSON, _no_store())
        is_voice = path == "/_voice" or path.startswith("/_voice/")
        if is_voice or _is_static_path(path, asset_prefix):
            return _resp("404 Not Found", MediaType.TEXT, _no_store(robots=is_voice))
        runtime = request.app.state.get(RUNTIME_STATE_KEY)
        try:
            vite = request.app.plugins.get(VitePlugin)
            inertia = request.app.plugins.get(InertiaPlugin)
        except KeyError:
            vite = inertia = None
        if not (isinstance(runtime, WebRuntime) and vite and inertia):
            body = _FALLBACK_404_HTML.format(
                pfx=esc_pfx, title=html.escape(wm.DEFAULT_SITE_TITLE), detail=html.escape(detail)
            )
            return _resp(body, MediaType.HTML, _no_store())

        ver, url = vite.asset_loader.version_id, _safe_inertia_url(request)
        if (
            is_inertia
            and request.method == "GET"
            and InertiaDetails(request).route_component is None
            and (cli_ver := request.headers.get("x-inertia-version")) is not None
            and cli_ver != ver
        ):
            return Response(
                b"",
                status_code=409,
                headers=_no_store(
                    **{"X-Inertia-Location": url, "X-Inertia-Version": ver, "Vary": "X-Inertia"}
                ),
            )

        st = exc if isinstance(exc, wm.PageNotFoundError) else None
        ch = (
            st.channel
            if st is not None and st.channel is not None
            else codec.parse_channel(
                request.query_params.getall("channel", []), has_beta=runtime.bundle_info.has_beta
            )
        )
        full_req = f"{path}?{request.url.query}" if request.url.query else path
        sec = next((s for s in _SECTIONS if path == f"/{s}" or path.startswith(f"/{s}/")), None)
        skip = (
            {
                t.strip()
                for t in request.headers.get("x-inertia-except-once-props", "").split(",")
                if t.strip()
            }
            if is_inertia
            else set()
        )
        raw_props: dict[str, object] = {
            "bundle": runtime.bundle_info,
            "supported_locales": list(LOCALES),
            "versions": runtime.versions,
            "channel": ch,
            "locale": codec.parse_optional_locale(request.query_params.get("locale")),
            "reason": st.reason if st else "page",
            "requested_path": _trunc(full_req, 256) or full_req,
            "resource_id": _trunc(st.resource_id, 128) if st else None,
            "requested_channel": st.requested_channel if st else None,
            "section": sec,
            "other_channel_match": st.other_channel_match if st else None,
        }
        props = {
            k: v
            for k, v in raw_props.items()
            if not (is_inertia and k in _ONCE_PROPS and k in skip)
        }
        page_props = PageProps(
            component="NotFound",
            url=url,
            version=ver,
            props=props,
            once_props=build_once_props_metadata(_ONCE_PROPS),
        )
        hdrs = _no_store(**{"Vary": "X-Inertia", "X-Inertia-Version": ver})
        if is_inertia:
            return _resp(page_props.to_dict(), MediaType.JSON, hdrs | {"X-Inertia": "true"})
        if is_head:
            return _resp(b"", MediaType.HTML, hdrs)
        wm.set_page_meta(request, title=f"404 — {wm.DEFAULT_SITE_TITLE}", not_found=True)
        ctx = InertiaResponse(
            content={}, component="NotFound", status_code=404
        ).create_template_context(request, page_props)
        return Template(
            template_name=inertia.config.root_template,
            context=ctx,
            status_code=404,
            media_type=MediaType.HTML,
            headers=hdrs,
        )

    return _handle


def create_app(settings: WebSettings | None = None, *, enable_vite: bool | None = None) -> Litestar:
    s = load_web_settings() if settings is None else settings
    pfx = controllers.normalize_robots_asset_prefix(s.asset_url)
    excl = rf"^{re.escape(pfx)}.*\.(?:png|ico)$" if pfx else r"^/static/.*\.(?:png|ico)$"
    return Litestar(
        route_handlers=controllers.get_route_handlers(include_voice=s.voice_dir is not None),
        dependencies={"runtime": Provide(provide_runtime)},
        exception_handlers={
            NotFoundException: _build_not_found_handler(s.asset_url),
            MethodNotAllowedException: _handle_method_not_allowed,
        },
        lifespan=[build_runtime_lifespan(s, sync_types=s.dev_mode and enable_vite is not False)],
        middleware=[ResponseHeadersMiddleware(pfx)],
        compression_config=CompressionConfig(
            backend="gzip",
            minimum_size=1024,
            gzip_compress_level=5,
            exclude=[r"^/favicon\.ico$", r"^/_internal/excel/", r"^/_voice/", excl],
        ),
        plugins=[
            VitePlugin(config=build_vite_config(s, enabled=enable_vite)),
            GranianPlugin(static="auto"),
        ],
        template_config=TemplateConfig(
            directory=s.web_root / "templates",
            engine=JinjaTemplateEngine,
            engine_callback=_build_jinja_callback(s.asset_url),
        ),
        openapi_config=None,
        logging_config=build_logging_config(level=s.log_level, json_logs=s.log_json),
        debug=s.debug,
    )
