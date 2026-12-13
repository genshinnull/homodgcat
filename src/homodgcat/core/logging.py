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
    root_logger = logging.getLogger(ROOT_LOGGER_NAME)
    previous_state = (list(root_logger.handlers), root_logger.level, root_logger.propagate)
    root_logger.handlers.clear()
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    root_logger.addHandler(handler)
    root_logger.propagate = False
    root_logger.setLevel(logging.DEBUG if log_level == logging.NOTSET else log_level)

    def _restore() -> None:
        root_logger.handlers[:] = previous_state[0]
        root_logger.setLevel(previous_state[1])
        root_logger.propagate = previous_state[2]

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
