from __future__ import annotations

import html
import re
from collections.abc import Callable, Mapping
from typing import override

from litestar import Litestar, MediaType, Request, Response
from litestar.config.compression import CompressionConfig
from litestar.datastructures import MutableScopeHeaders, State
from litestar.di import Provide
from litestar.enums import ScopeType
from litestar.exceptions import NotFoundException
from litestar.middleware import ASGIMiddleware
from litestar.plugins.jinja import JinjaTemplateEngine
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

from homodgcat.web.controllers import (
    FaviconController,
    HealthController,
    InternalHelperController,
    PageController,
    RobotsController,
    normalize_robots_asset_prefix,
)
from homodgcat.web.logging import build_logging_config
from homodgcat.web.models import (
    BUNDLE_DOWNLOAD_URL,
    DEFAULT_SITE_DESCRIPTION,
    DEFAULT_SITE_TITLE,
    GITHUB_REPO_URL,
)
from homodgcat.web.settings import WebSettings, load_web_settings
from homodgcat.web.state import build_runtime_lifespan, provide_runtime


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
        path = str(scope.get("path", ""))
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

    @override
    async def handle(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
        next_app: ASGIApp,
    ) -> None:
        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableScopeHeaders.from_message(message=message)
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


_NOT_FOUND_HTML = """<!DOCTYPE html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <link rel="icon" href="{favicon_ico_url}" sizes="16x16 24x24 32x32 48x48" />
    <link rel="icon" type="image/png" sizes="192x192" href="{favicon_png_url}" />
    <link rel="apple-touch-icon" sizes="180x180" href="{apple_touch_icon_url}" />
    <meta name="color-scheme" content="light dark" />
    <title>404 — {title}</title>
    <style>
      :root {{
        color-scheme: light dark;
        --bg: light-dark(#f8f9fb, #10131a);
        --card: light-dark(#ffffff, #171c26);
        --fg: light-dark(#1a202c, #f1f4f9);
        --muted: light-dark(#526074, #a4b0c2);
        --border: light-dark(#d9dfe8, #2c3547);
        --primary: light-dark(#1f5eb8, #6ea8f7);
      }}
      * {{ box-sizing: border-box; }}
      body {{
        margin: 0;
        min-height: 100vh;
        display: grid;
        place-items: center;
        padding: 1.5rem;
        font-family: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, sans-serif;
        background: var(--bg);
        color: var(--fg);
      }}
      main {{
        width: 100%;
        max-width: 30rem;
        border: 1px solid var(--border);
        border-radius: 0.75rem;
        background: var(--card);
        padding: 1.75rem;
      }}
      .code {{
        margin: 0 0 0.5rem;
        font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
        font-size: 0.875rem;
        font-weight: 600;
        color: var(--primary);
      }}
      h1 {{ margin: 0 0 0.5rem; font-size: 1.25rem; line-height: 1.3; }}
      p {{
        margin: 0 0 1.25rem;
        font-size: 0.875rem;
        line-height: 1.55;
        color: var(--muted);
        overflow-wrap: anywhere;
      }}
      nav {{ display: flex; flex-wrap: wrap; gap: 0.5rem; }}
      a {{
        display: inline-flex;
        align-items: center;
        padding: 0.45rem 0.85rem;
        border-radius: 0.5rem;
        border: 1px solid var(--border);
        font-size: 0.8125rem;
        font-weight: 500;
        color: var(--fg);
        text-decoration: none;
      }}
      a.primary {{
        background: var(--primary);
        border-color: var(--primary);
        color: #ffffff;
      }}
    </style>
  </head>
  <body>
    <main>
      <p class="code">404</p>
      <h1>Page not found</h1>
      <p>{detail}</p>
      <nav aria-label="Recovery navigation">
        <a href="/" class="primary">Home</a>
        <a href="/excel">Excel</a>
        <a href="/text">Text Search</a>
        <a href="/dialogue">Dialogue</a>
        <a href="/changelog">Changelog</a>
      </nav>
    </main>
  </body>
</html>
"""


def _build_not_found_handler(
    asset_url: str,
) -> Callable[[Request[object, object, State], NotFoundException], Response[object]]:
    normalized_prefix = asset_url.rstrip("/")
    favicon_ico_url = html.escape(f"{normalized_prefix}/favicon.ico")
    favicon_png_url = html.escape(f"{normalized_prefix}/favicon.png")
    apple_touch_icon_url = html.escape(f"{normalized_prefix}/apple-touch-icon.png")

    def _handle_not_found(
        request: Request[object, object, State],
        exc: NotFoundException,
    ) -> Response[object]:
        detail = exc.detail or "Not Found"
        accept = request.headers.get("accept", "")
        is_inertia = request.headers.get("x-inertia", "").lower() == "true"
        if request.url.path.startswith("/_internal/") or (
            not is_inertia and "application/json" in accept and "text/html" not in accept
        ):
            return Response(
                content={"status_code": 404, "detail": detail},
                status_code=404,
                media_type=MediaType.JSON,
            )
        return Response(
            content=_NOT_FOUND_HTML.format(
                title=html.escape(DEFAULT_SITE_TITLE),
                detail=html.escape(detail),
                favicon_ico_url=favicon_ico_url,
                favicon_png_url=favicon_png_url,
                apple_touch_icon_url=apple_touch_icon_url,
            ),
            status_code=404,
            media_type=MediaType.HTML,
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
    return Litestar(
        route_handlers=[
            HealthController,
            RobotsController,
            FaviconController,
            PageController,
            InternalHelperController,
        ],
        dependencies={"runtime": Provide(provide_runtime)},
        exception_handlers={NotFoundException: _build_not_found_handler(resolved.asset_url)},
        lifespan=[
            build_runtime_lifespan(
                resolved,
                sync_types=resolved.dev_mode and enable_vite is not False,
            )
        ],
        middleware=[
            RobotsHeaderMiddleware(asset_prefix),
            NormalizeVaryMiddleware(),
        ],
        compression_config=CompressionConfig(
            backend="gzip",
            minimum_size=1024,
            gzip_compress_level=5,
            exclude=[
                r"^/favicon\.ico$",
                r"^/_internal/excel/",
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
