"""Ports used by the challenge and miner containers.

Env vars:
    RT_CHALLENGE_DOCKER_PORT  (default 10001)
    RT_MINER_DOCKER_PORT      (default 10002)
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class ContainersConfig(BaseSettings):
    CHALLENGE_DOCKER_PORT: int = Field(
        default=10001, ge=1, le=65535, description="Port for challenge containers"
    )
    MINER_DOCKER_PORT: int = Field(
        default=10002, ge=1, le=65535, description="Port for miner containers"
    )

    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="RT_", extra="ignore"
    )


containers_config = ContainersConfig()

__all__ = ["ContainersConfig", "containers_config"]
