from __future__ import annotations

import html
import re
from collections.abc import Callable, Mapping
from typing import override
from urllib.parse import quote

import msgspec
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
from litestar_vite import (
    InertiaConfig,
    PathConfig,
    RuntimeConfig,
    ViteConfig,
    VitePlugin,
)
from litestar_vite.inertia import InertiaResponse
from litestar_vite.inertia.helpers import build_once_props_metadata
from litestar_vite.inertia.plugin import InertiaPlugin
from litestar_vite.inertia.request import InertiaDetails
from litestar_vite.inertia.types import PageProps

from homodgcat.core.types import LOCALES, Channel
from homodgcat.web.codec import parse_channel, parse_optional_locale
from homodgcat.web.controllers import (
    FaviconController,
    HealthController,
    InternalHelperController,
    PageController,
    RobotsController,
    VoiceController,
    normalize_robots_asset_prefix,
)
from homodgcat.web.logging import build_logging_config
from homodgcat.web.models import (
    BUNDLE_DOWNLOAD_URL,
    DEFAULT_SITE_DESCRIPTION,
    DEFAULT_SITE_TITLE,
    GITHUB_REPO_URL,
    NotFoundPageProps,
    NotFoundSection,
    PageNotFoundError,
    set_page_meta,
)
from homodgcat.web.settings import WebSettings, load_web_settings
from homodgcat.web.state import (
    RUNTIME_STATE_KEY,
    WebRuntime,
    build_runtime_lifespan,
    provide_runtime,
)


def _default_site_title(_context: Mapping[str, object]) -> str:
    return DEFAULT_SITE_TITLE


def _default_site_description(_context: Mapping[str, object]) -> str:
    return DEFAULT_SITE_DESCRIPTION


def _github_repo_url(_context: Mapping[str, object]) -> str:
    return GITHUB_REPO_URL


def _bundle_download_url(_context: Mapping[str, object]) -> str:
    return BUNDLE_DOWNLOAD_URL


class RobotsHeaderMiddleware(ASGIMiddleware):
    scopes = (ScopeType.HTTP,)

    def __init__(self, asset_prefix: str | None) -> None:
        self.asset_prefix = asset_prefix

    def _is_bypassed(self, scope: Scope) -> bool:
        path = _normalize_request_path(str(scope.get("path", "")))
        if path == "/" and not scope.get("query_string"):
            return True
        if path in {"/robots.txt", "/favicon.ico"}:
            return True
        return self.asset_prefix is not None and path.startswith(self.asset_prefix)

    @override
    async def handle(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        next_app: ASGIApp,
    ) -> None:
        if self._is_bypassed(scope):
            await next_app(scope, receive, send)
            return

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableScopeHeaders.from_message(message=message)
                headers.setdefault("X-Robots-Tag", "noindex, nofollow")
            await send(message)

        await next_app(scope, receive, send_wrapper)


class NormalizeVaryMiddleware(ASGIMiddleware):
    scopes = (ScopeType.HTTP,)

    def __init__(self, asset_prefix: str | None = None) -> None:
        self.asset_prefix = asset_prefix

    @override
    async def handle(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        next_app: ASGIApp,
    ) -> None:
        normalized_path = _normalize_request_path(str(scope.get("path", "")))
        is_static_path = _is_static_not_found_path(normalized_path, self.asset_prefix)

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableScopeHeaders.from_message(message=message)
                if message.get("status") == 404:
                    headers.setdefault("Cache-Control", "no-store")
                    if (
                        is_static_path
                        and headers.get("content-type", "").lower().startswith("application/json")
                        and headers.get("content-length") == "0"
                    ):
                        headers["Content-Type"] = "text/plain; charset=utf-8"
                raw_values = headers.getall("vary", [])
                if raw_values and (len(raw_values) > 1 or "," in raw_values[0]):
                    seen: set[str] = set()
                    deduped: list[str] = []
                    for raw_val in raw_values:
                        for part in raw_val.split(","):
                            token = part.strip()
                            lowered = token.lower()
                            if token and lowered not in seen:
                                seen.add(lowered)
                                deduped.append(token)
                    if deduped:
                        headers["Vary"] = ", ".join(deduped)
            await send(message)

        await next_app(scope, receive, send_wrapper)


def _build_jinja_callback(asset_url: str) -> Callable[[JinjaTemplateEngine], None]:
    normalized_prefix = asset_url.rstrip("/")

    def _static_asset_url(_context: Mapping[str, object], asset_path: str) -> str:
        return f"{normalized_prefix}/{asset_path.lstrip('/')}"

    def _configure_jinja_engine(engine: JinjaTemplateEngine) -> None:
        engine.register_template_callable("default_site_title", _default_site_title)
        engine.register_template_callable("default_site_description", _default_site_description)
        engine.register_template_callable("github_repo_url", _github_repo_url)
        engine.register_template_callable("bundle_download_url", _bundle_download_url)
        engine.register_template_callable("static_asset_url", _static_asset_url)

    return _configure_jinja_engine


def build_vite_config(
    settings: WebSettings,
    *,
    enabled: bool | None = None,
) -> ViteConfig:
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
        inertia=InertiaConfig(
            root_template="base.html.j2",
            use_script_element=True,
        ),
        types=None,
    )


_MAX_REQUESTED_PATH_CHARS = 256
_MAX_RESOURCE_ID_CHARS = 128
_ONCE_NOT_FOUND_PROPS: tuple[str, ...] = ("bundle", "supported_locales", "versions")

_FALLBACK_NOT_FOUND_HTML = """<!DOCTYPE html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <link rel="icon" href="{favicon_ico_url}" sizes="16x16 24x24 32x32 48x48" />
    <link rel="icon" type="image/png" sizes="192x192" href="{favicon_png_url}" />
    <link rel="apple-touch-icon" sizes="180x180" href="{apple_touch_icon_url}" />
    <meta name="color-scheme" content="light dark" />
    <title>404 — {title}</title>
  </head>
  <body>
    <main>
      <h1>404 — Page not found</h1>
      <p>{detail}</p>
      <p><a href="/">Home</a></p>
    </main>
  </body>
</html>
"""


def _normalize_request_path(path: str) -> str:
    if not path:
        return "/"
    return "/" + path.lstrip("/")


def _infer_not_found_section(path: str) -> NotFoundSection | None:
    if path == "/excel" or path.startswith("/excel/"):
        return "excel"
    if path == "/text" or path.startswith("/text/"):
        return "text"
    if path == "/dialogue" or path.startswith("/dialogue/"):
        return "dialogue"
    if path == "/changelog" or path.startswith("/changelog/"):
        return "changelog"
    return None


def _safe_inertia_url(request: Request[object, object, State]) -> str:
    raw_path = request.scope.get("raw_path")
    if isinstance(raw_path, (bytes, bytearray)) and raw_path:
        raw_text = bytes(raw_path).split(b"?", 1)[0].decode("utf-8", errors="replace")
        safe_path = quote(_normalize_request_path(raw_text), safe="/:@!$&'()*+,;=-._~%")
    else:
        safe_path = quote(
            _normalize_request_path(request.url.path),
            safe="/:@!$&'()*+,;=-._~",
        )
    raw_query = request.scope.get("query_string")
    if isinstance(raw_query, (bytes, bytearray)) and raw_query:
        query = bytes(raw_query).decode("utf-8", errors="replace")
    else:
        query = request.url.query
    return f"{safe_path}?{query}" if query else safe_path


def _format_requested_path(normalized_path: str, query: str) -> str:
    full = f"{normalized_path}?{query}" if query else normalized_path
    if len(full) <= _MAX_REQUESTED_PATH_CHARS:
        return full
    return f"{full[:_MAX_REQUESTED_PATH_CHARS]}…"


def _truncate_display(value: str | None, max_chars: int) -> str | None:
    if value is None or len(value) <= max_chars:
        return value
    return f"{value[:max_chars]}…"


def _parse_accept_q(params: list[str]) -> float:
    for param in params:
        key, sep, val = param.partition("=")
        if sep and key.strip().lower() == "q":
            try:
                q_val = float(val.strip())
            except ValueError:
                return 0.0
            return max(0.0, min(1.0, q_val))
    return 1.0


def _prefers_json(accept: str) -> bool:
    if not accept.strip():
        return False
    json_q: float | None = None
    html_q: float | None = None
    text_wildcard_q: float | None = None
    for item in accept.split(","):
        parts = item.split(";")
        media_range = parts[0].strip().lower()
        if not media_range:
            continue
        q_val = _parse_accept_q(parts[1:])
        if media_range == "application/json":
            json_q = q_val if json_q is None else max(json_q, q_val)
        elif media_range == "text/html":
            html_q = q_val if html_q is None else max(html_q, q_val)
        elif media_range == "text/*":
            text_wildcard_q = q_val if text_wildcard_q is None else max(text_wildcard_q, q_val)
    if json_q is None or json_q <= 0.0:
        return False
    if html_q is not None:
        return json_q > html_q
    if text_wildcard_q is not None:
        return json_q > text_wildcard_q
    return True


def _is_static_not_found_path(path: str, asset_prefix: str | None) -> bool:
    if path in {"/favicon.ico", "/static"} or path.startswith("/static/"):
        return True
    if asset_prefix is None:
        return False
    bare_prefix = asset_prefix.rstrip("/")
    return path == bare_prefix or path.startswith(asset_prefix)


def _resolve_not_found_channel(
    request: Request[object, object, State],
    runtime: WebRuntime,
) -> Channel:
    return parse_channel(
        request.query_params.getall("channel", []),
        has_beta=runtime.bundle_info.has_beta,
    )


def _handle_method_not_allowed(
    request: Request[object, object, State],
    exc: MethodNotAllowedException,
) -> Response[object]:
    headers: dict[str, str] = {}
    if exc.headers:
        for key, val in exc.headers.items():
            headers["Allow" if key.lower() == "allow" else key] = val
    headers["Cache-Control"] = "no-store"
    headers["X-Robots-Tag"] = "noindex, nofollow"
    detail = exc.detail or "Method Not Allowed"
    if request.method == "HEAD":
        return Response(
            content=b"",
            status_code=405,
            media_type=MediaType.JSON,
            headers=headers,
        )
    return Response(
        content={"status_code": 405, "detail": detail},
        status_code=405,
        media_type=MediaType.JSON,
        headers=headers,
    )


def _build_not_found_handler(
    asset_url: str,
) -> Callable[[Request[object, object, State], NotFoundException], Response[object] | Template]:
    normalized_prefix = asset_url.rstrip("/")
    asset_prefix = normalize_robots_asset_prefix(asset_url)
    favicon_ico_url = html.escape(f"{normalized_prefix}/favicon.ico")
    favicon_png_url = html.escape(f"{normalized_prefix}/favicon.png")
    apple_touch_icon_url = html.escape(f"{normalized_prefix}/apple-touch-icon.png")

    def _handle_not_found(
        request: Request[object, object, State],
        exc: NotFoundException,
    ) -> Response[object] | Template:
        detail = exc.detail or "Not Found"
        is_head = request.method == "HEAD"
        path = _normalize_request_path(request.url.path)
        accept = request.headers.get("accept", "")
        is_inertia = request.headers.get("x-inertia") == "true"
        if path.startswith("/_internal/") or (not is_inertia and _prefers_json(accept)):
            return Response(
                content=b"" if is_head else {"status_code": 404, "detail": detail},
                status_code=404,
                media_type=MediaType.JSON,
                headers={
                    "Cache-Control": "no-store",
                    "X-Robots-Tag": "noindex, nofollow",
                },
            )
        if path == "/_voice" or path.startswith("/_voice/"):
            return Response(
                content=b"" if is_head else "404 Not Found",
                status_code=404,
                media_type=MediaType.TEXT,
                headers={
                    "Cache-Control": "no-store",
                    "X-Robots-Tag": "noindex, nofollow",
                },
            )
        if _is_static_not_found_path(path, asset_prefix):
            return Response(
                content=b"" if is_head else "404 Not Found",
                status_code=404,
                media_type=MediaType.TEXT,
                headers={"Cache-Control": "no-store"},
            )
        runtime = request.app.state.get(RUNTIME_STATE_KEY)
        try:
            vite_plugin = request.app.plugins.get(VitePlugin)
            inertia_plugin = request.app.plugins.get(InertiaPlugin)
        except KeyError:
            vite_plugin = None
            inertia_plugin = None
        if (
            isinstance(runtime, WebRuntime)
            and vite_plugin is not None
            and inertia_plugin is not None
        ):
            version_id = vite_plugin.asset_loader.version_id
            inertia_url = _safe_inertia_url(request)
            if (
                is_inertia
                and request.method == "GET"
                and InertiaDetails(request).route_component is None
            ):
                client_version = request.headers.get("x-inertia-version")
                if client_version is not None and client_version != version_id:
                    return Response(
                        content=b"",
                        status_code=409,
                        headers={
                            "X-Inertia-Location": inertia_url,
                            "X-Inertia-Version": version_id,
                            "Vary": "X-Inertia",
                            "Cache-Control": "no-store",
                            "X-Robots-Tag": "noindex, nofollow",
                        },
                    )
            is_structured = isinstance(exc, PageNotFoundError)
            resolved_channel = (
                exc.channel
                if is_structured and exc.channel is not None
                else _resolve_not_found_channel(request, runtime)
            )
            page_model = NotFoundPageProps(
                bundle=runtime.bundle_info,
                supported_locales=list(LOCALES),
                versions=runtime.versions,
                channel=resolved_channel,
                locale=parse_optional_locale(request.query_params.get("locale")),
                reason=exc.reason if is_structured else "page",
                requested_path=_format_requested_path(path, request.url.query),
                resource_id=(
                    _truncate_display(exc.resource_id, _MAX_RESOURCE_ID_CHARS)
                    if is_structured
                    else None
                ),
                requested_channel=exc.requested_channel if is_structured else None,
                section=_infer_not_found_section(path),
                other_channel_match=exc.other_channel_match if is_structured else None,
            )
            except_once: set[str] = set()
            if is_inertia:
                raw_except_once = request.headers.get("x-inertia-except-once-props", "")
                except_once = {
                    token.strip() for token in raw_except_once.split(",") if token.strip()
                }
            props: dict[str, object] = {
                field_info.encode_name: getattr(page_model, field_info.name)
                for field_info in msgspec.structs.fields(NotFoundPageProps)
                if not (
                    is_inertia
                    and field_info.encode_name in _ONCE_NOT_FOUND_PROPS
                    and field_info.encode_name in except_once
                )
            }
            page_props = PageProps(
                component="NotFound",
                url=inertia_url,
                version=version_id,
                props=props,
                once_props=build_once_props_metadata(_ONCE_NOT_FOUND_PROPS),
            )
            common_headers = {
                "Cache-Control": "no-store",
                "Vary": "X-Inertia",
                "X-Inertia-Version": version_id,
                "X-Robots-Tag": "noindex, nofollow",
            }
            if is_inertia:
                inertia_headers = {**common_headers, "X-Inertia": "true"}
                return Response(
                    content=b"" if is_head else page_props.to_dict(),
                    status_code=404,
                    media_type=MediaType.JSON,
                    headers=inertia_headers,
                )
            if is_head:
                return Response(
                    content=b"",
                    status_code=404,
                    media_type=MediaType.HTML,
                    headers=common_headers,
                )
            set_page_meta(
                request,
                title=f"404 — {DEFAULT_SITE_TITLE}",
                description=DEFAULT_SITE_DESCRIPTION,
                not_found=True,
            )
            helper = InertiaResponse(content={}, component="NotFound", status_code=404)
            context = helper.create_template_context(request, page_props)
            return Template(
                template_name=inertia_plugin.config.root_template,
                context=context,
                status_code=404,
                media_type=MediaType.HTML,
                headers=common_headers,
            )
        return Response(
            content=(
                b""
                if is_head
                else _FALLBACK_NOT_FOUND_HTML.format(
                    title=html.escape(DEFAULT_SITE_TITLE),
                    detail=html.escape(detail),
                    favicon_ico_url=favicon_ico_url,
                    favicon_png_url=favicon_png_url,
                    apple_touch_icon_url=apple_touch_icon_url,
                )
            ),
            status_code=404,
            media_type=MediaType.HTML,
            headers={
                "Cache-Control": "no-store",
                "X-Robots-Tag": "noindex, nofollow",
            },
        )

    return _handle_not_found


def create_app(
    settings: WebSettings | None = None,
    *,
    enable_vite: bool | None = None,
) -> Litestar:
    resolved = load_web_settings() if settings is None else settings
    vite_plugin = VitePlugin(config=build_vite_config(resolved, enabled=enable_vite))
    template_config = TemplateConfig(
        directory=resolved.web_root / "templates",
        engine=JinjaTemplateEngine,
        engine_callback=_build_jinja_callback(resolved.asset_url),
    )
    asset_prefix = normalize_robots_asset_prefix(resolved.asset_url)
    static_binary_exclude = (
        rf"^{re.escape(asset_prefix)}.*\.(?:png|ico)$"
        if asset_prefix is not None
        else r"^/static/.*\.(?:png|ico)$"
    )
    route_handlers: list[type[object]] = [
        HealthController,
        RobotsController,
        FaviconController,
        PageController,
        InternalHelperController,
    ]
    if resolved.voice_dir is not None:
        route_handlers.append(VoiceController)
    return Litestar(
        route_handlers=route_handlers,
        dependencies={"runtime": Provide(provide_runtime)},
        exception_handlers={
            NotFoundException: _build_not_found_handler(resolved.asset_url),
            MethodNotAllowedException: _handle_method_not_allowed,
        },
        lifespan=[
            build_runtime_lifespan(
                resolved,
                sync_types=resolved.dev_mode and enable_vite is not False,
            )
        ],
        middleware=[
            RobotsHeaderMiddleware(asset_prefix),
            NormalizeVaryMiddleware(asset_prefix),
        ],
        compression_config=CompressionConfig(
            backend="gzip",
            minimum_size=1024,
            gzip_compress_level=5,
            exclude=[
                r"^/favicon\.ico$",
                r"^/_internal/excel/",
                r"^/_voice/",
                static_binary_exclude,
            ],
        ),
        plugins=[vite_plugin, GranianPlugin(static="auto")],
        template_config=template_config,
        openapi_config=None,
        logging_config=build_logging_config(
            level=resolved.log_level,
            json_logs=resolved.log_json,
        ),
        debug=resolved.debug,
    )
