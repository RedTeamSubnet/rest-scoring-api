"""Settings for the challenge and miner containers.

Env vars:
    RT_CHALLENGE_DOCKER_PORT  (default 10001)
    RT_MINER_DOCKER_PORT      (default 10002)
    RT_CHALLENGE_API_KEY      (X-API-Key for challenge results; unset sends none)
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
    CHALLENGE_API_KEY: str = Field(
        default="", description="X-API-Key for challenge results", repr=False
    )

    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="RT_", extra="ignore"
    )


containers_config = ContainersConfig()

__all__ = ["ContainersConfig", "containers_config"]
