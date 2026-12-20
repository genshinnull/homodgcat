from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import override

import msgspec
from litestar.logging import LoggingConfig

_JSON_ENCODER = msgspec.json.Encoder()


class JsonLogFormatter(logging.Formatter):
    @override
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return _JSON_ENCODER.encode(payload).decode("utf-8")


def build_logging_config(*, level: str, json_logs: bool) -> LoggingConfig:
    if json_logs:
        formatter_cfg: dict[str, object] = {"()": "homodgcat.web.logging.JsonLogFormatter"}
    else:
        formatter_cfg = {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"}
    return LoggingConfig(
        root={"level": level, "handlers": ["queue_listener"]},
        loggers={
            "litestar": {
                "level": level,
                "handlers": ["queue_listener"],
                "propagate": False,
            }
        },
        formatters={"standard": formatter_cfg},
        log_exceptions="always",
        disable_stack_trace={404, 405, ValueError},
    )
