from __future__ import annotations

import logging
import multiprocessing
import sys
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor

LOG_FORMAT = "%(levelname)s %(name)s: %(message)s"
ROOT_LOGGER_NAME = "homodgcat"


def current_log_level() -> int:
    level = logging.getLogger(ROOT_LOGGER_NAME).getEffectiveLevel()
    return logging.DEBUG if level == logging.NOTSET else level


def configure_logging(log_level: int) -> Callable[[], None]:
    root = logging.getLogger(ROOT_LOGGER_NAME)
    prev_handlers, prev_level, prev_propagate = list(root.handlers), root.level, root.propagate
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    root.handlers[:] = [handler]
    root.propagate = False
    root.setLevel(logging.DEBUG if log_level == logging.NOTSET else log_level)

    def _restore() -> None:
        root.handlers[:] = prev_handlers
        root.setLevel(prev_level)
        root.propagate = prev_propagate

    return _restore


def configure_worker_logging(log_level: int) -> None:
    configure_logging(log_level)


def spawn_executor(max_workers: int) -> ProcessPoolExecutor:
    return ProcessPoolExecutor(
        max_workers=max_workers,
        mp_context=multiprocessing.get_context("spawn"),
        initializer=configure_worker_logging,
        initargs=(current_log_level(),),
    )
