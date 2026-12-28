"""Logger settings, using the same beans_logging setup as rest-core-api.

Env vars:
    RT_SCORING_API_LOGGING_LEVEL  (see ScoringApiMainConfig; default INFO)
    RT_SCORING_API_LOGS_DIR       (default ./logs)
"""

import os

from beans_logging.config import FileConfigPM as BaseFileConfigPM
from beans_logging_fastapi import LoggerConfigPM as BaseLoggerConfigPM
from pydantic import Field, model_validator
from typing_extensions import Self


class FileConfigPM(BaseFileConfigPM):
    logs_dir: str = Field(
        default_factory=lambda: os.getenv("RT_SCORING_API_LOGS_DIR") or "./logs",
        min_length=2,
        max_length=1024,
    )


class LoggerConfigPM(BaseLoggerConfigPM):
    app_name: str = Field(default="rest-scoring-api", min_length=1, max_length=128)
    file: FileConfigPM = Field(default_factory=FileConfigPM)  # type: ignore

    @model_validator(mode="after")
    def _disable_diagnose(self) -> Self:
        """Never print local variables in tracebacks: they include miner tokens."""
        for handler in self.handlers.values():
            handler.diagnose = False
        return self


__all__ = ["FileConfigPM", "LoggerConfigPM"]
