"""Commit lifecycle policy.

Env vars:
    RT_TESTNET          (default false; forces COMMIT_COOLDOWN to 30)
    RT_COMMIT_COOLDOWN  (default 86400 seconds before a commit becomes QUEUED)
"""

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from typing_extensions import Self


class CommitConfig(BaseSettings):
    TESTNET: bool = Field(default=False, description="Testnet mode")
    COMMIT_COOLDOWN: int = Field(
        default=3600 * 24,
        ge=1,
        description="Seconds a commit must wait before it becomes QUEUED",
    )

    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="RT_", extra="ignore"
    )

    @model_validator(mode="after")
    def _apply_testnet(self) -> Self:
        if self.TESTNET:
            self.COMMIT_COOLDOWN = 30
        return self


commit_config = CommitConfig()

__all__ = ["CommitConfig", "commit_config"]
