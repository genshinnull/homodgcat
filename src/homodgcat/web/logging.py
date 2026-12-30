from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import override
from urllib.parse import parse_qs, unquote_plus

import msgspec
from litestar.enums import ScopeType
from litestar.logging import LoggingConfig
from litestar.types import ASGIApp, Message, Receive, Scope, Send

_REQUEST_LOGGER = logging.getLogger("homodgcat.web.request")
_MAX_QUERY_LEN = 512
_MAX_TEXT_LEN = 256
_MAX_SHORT_LEN = 128
_QUERY_FIELDS: tuple[tuple[str, int], ...] = (
    ("q", _MAX_TEXT_LEN),
    ("speaker", _MAX_SHORT_LEN),
    ("key", _MAX_SHORT_LEN),
    ("channel", 16),
    ("locale", 16),
)
_HEADER_FIELDS: tuple[tuple[bytes, str, int], ...] = (
    (b"cf-ray", "cf_ray", 64),
    (b"cf-ipcountry", "cf_country", 16),
    (b"cf-connecting-ip", "cf_ip", 64),
    (b"referer", "referer", _MAX_TEXT_LEN),
    (b"user-agent", "user_agent", _MAX_TEXT_LEN),
)


def normalize_path(path: str) -> str:
    return "/" + path.lstrip("/") if path else "/"


def is_static_path(path: str, asset_prefix: str | None) -> bool:
    if path in {"/favicon.ico", "/static"} or path.startswith("/static/"):
        return True
    return asset_prefix is not None and (
        path == asset_prefix.rstrip("/") or path.startswith(asset_prefix)
    )


def _clip(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[:limit]


def _extract_headers(scope: Scope) -> dict[bytes, str]:
    raw_headers = scope.get("headers")
    if raw_headers is None:
        return {}
    out: dict[bytes, str] = {}
    for key, val in raw_headers:
        k = bytes(key).lower()
        if k not in out:
            out[k] = bytes(val).decode("latin-1", "replace").strip()
    return out


def _extract_request_fields(
    scope: Scope, *, method: str, path: str, status: int, duration_ms: float
) -> dict[str, object]:
    headers = _extract_headers(scope)
    fields: dict[str, object] = {
        "event": "http_request",
        "method": method,
        "path": path,
        "status": status,
        "duration_ms": duration_ms,
        "is_inertia": headers.get(b"x-inertia") == "true",
    }
    raw_qs = scope.get("query_string")
    if isinstance(raw_qs, (bytes, bytearray)) and raw_qs:
        qs_text = bytes(raw_qs).decode("utf-8", "replace")
        decoded_qs = unquote_plus(qs_text)
        if decoded_qs:
            fields["query"] = _clip(decoded_qs, _MAX_QUERY_LEN)
        parsed = parse_qs(qs_text, keep_blank_values=False)
        for param, limit in _QUERY_FIELDS:
            values = parsed.get(param)
            if values and (cleaned := values[0].strip()):
                fields[param] = _clip(cleaned, limit)
    for header_key, field_name, limit in _HEADER_FIELDS:
        if val := headers.get(header_key):
            fields[field_name] = _clip(val, limit)
    return fields


class JsonLogFormatter(logging.Formatter):
    @override
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        extra_fields = getattr(record, "fields", None)
        if isinstance(extra_fields, Mapping):
            for key, val in extra_fields.items():
                if isinstance(key, str):
                    payload.setdefault(key, val)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return msgspec.json.encode(payload).decode("utf-8")


def wrap_request_logging(next_app: ASGIApp, *, asset_prefix: str | None) -> ASGIApp:
    async def _asgi(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != ScopeType.HTTP:
            await next_app(scope, receive, send)
            return
        path = normalize_path(str(scope.get("path", "")))
        if is_static_path(path, asset_prefix):
            await next_app(scope, receive, send)
            return
        method = str(scope.get("method", "GET"))
        started = time.perf_counter()
        status: int | None = None

        async def send_wrapper(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
            await send(message)

        try:
            await next_app(scope, receive, send_wrapper)
        finally:
            final_status = 500 if status is None else status
            if not (path == "/health" and final_status == 200):
                duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
                fields = _extract_request_fields(
                    scope,
                    method=method,
                    path=path,
                    status=final_status,
                    duration_ms=duration_ms,
                )
                level = (
                    logging.ERROR
                    if final_status >= 500
                    else logging.WARNING
                    if 400 <= final_status < 500 and final_status != 404
                    else logging.INFO
                )
                _REQUEST_LOGGER.log(
                    level,
                    "%s %s -> %d (%.1fms)",
                    method,
                    path,
                    final_status,
                    duration_ms,
                    extra={"fields": fields},
                )

    return _asgi


def build_logging_config(*, level: str, json_logs: bool) -> LoggingConfig:
    fmt: dict[str, object] = (
        {"()": "homodgcat.web.logging.JsonLogFormatter"}
        if json_logs
        else {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"}
    )
    return LoggingConfig(
        root={"level": level, "handlers": ["queue_listener"]},
        loggers={"litestar": {"level": level, "handlers": ["queue_listener"], "propagate": False}},
        formatters={"standard": fmt},
        log_exceptions="always",
        disable_stack_trace=set[int | type[Exception]](range(400, 500)),
    )
