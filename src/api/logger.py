"""The one logger of the scoring API.

Usage:
    from .logger import logger

    logger.success("Commit scored")

Colors: ERROR red, WARNING orange, SUCCESS green, DEBUG blue, INFO default.
"""

import logging

from beans_logging_fastapi import Logger, add_logger, logger
from fastapi import FastAPI

from .config.logger import LoggerConfigPM

# Libraries that flood the output when the scorer runs at DEBUG.
_NOISY_LIBRARIES = ("docker", "urllib3")


def setup_logger(app: FastAPI, level: str) -> None:
    """Configure all logging once, at startup."""
    logger.level("WARNING", color="<fg 208><bold>")  # orange

    config = LoggerConfigPM()
    config.level.base = level
    add_logger(app=app, config=config)

    for name in _NOISY_LIBRARIES:
        logging.getLogger(name).setLevel(logging.INFO)


__all__ = ["Logger", "logger", "setup_logger"]
