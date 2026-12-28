"""Logger settings, using the same beans_logging setup as rest-core-api.

Env vars:
    RT_SCORING_API_LOGGING_LEVEL  (see ScoringApiMainConfig; default INFO)
    RT_SCORING_API_LOGS_DIR       (default ./logs)
"""

import os

from beans_logging.config import FileConfigPM as BaseFileConfigPM
from beans_logging.constants import DEFAULT_STD_HANDLER_NAME
from beans_logging.schemas import FormatType
from beans_logging.typing import Record
from beans_logging_fastapi import LoggerConfigPM as BaseLoggerConfigPM
from beans_logging_fastapi.formats import id_file_format, id_std_format
from pydantic import Field, model_validator
from typing_extensions import Self


def _with_commit(format_: str, record: Record) -> str:
    """Put the commit and miner being scored in front of the message."""
    parts = []
    if record["extra"].get("commit_id"):
        parts.append("commit={extra[commit_id]}")
    if record["extra"].get("miner_uid") is not None:
        parts.append("uid={extra[miner_uid]}")
    if not parts:
        return format_
    return format_.replace("{message}", f"({' '.join(parts)}) {{message}}")


def std_format(record: Record) -> str:
    return _with_commit(id_std_format(record), record)


def file_format(record: Record) -> str:
    return _with_commit(id_file_format(record), record)


class FileConfigPM(BaseFileConfigPM):
    logs_dir: str = Field(
        default_factory=lambda: os.getenv("RT_SCORING_API_LOGS_DIR") or "./logs",
        min_length=2,
        max_length=1024,
    )


class LoggerConfigPM(BaseLoggerConfigPM):
    app_name: str = Field(default="rest-scoring-api", min_length=1, max_length=128)
    default_format: FormatType = Field(default=file_format)
    file: FileConfigPM = Field(default_factory=FileConfigPM)  # type: ignore

    @model_validator(mode="after")
    def _customize_handlers(self) -> Self:
        self.handlers[DEFAULT_STD_HANDLER_NAME].format_ = std_format
        for handler in self.handlers.values():
            # Never print local variables in tracebacks: they include miner tokens.
            handler.diagnose = False
        return self


__all__ = ["FileConfigPM", "LoggerConfigPM"]
