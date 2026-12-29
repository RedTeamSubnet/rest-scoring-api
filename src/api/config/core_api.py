"""Connection settings for rest-core-api.

Env vars:
    RT_CORE_API_URL  (base URL of rest-core-api, including /api/v1)
    RT_CORE_API_KEY  (X-API-KEY used for rest-core-api requests)
    RT_CORE_API_BASELINE_NEURON_ID  (neuron that owns baseline commits)
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class CoreApiConfig(BaseSettings):
    URL: str = Field(
        default="",
        description="Base URL for rest-core-api submission reads",
    )
    KEY: str = Field(
        default="",
        description="X-API-KEY used for rest-core-api requests",
        repr=False,
    )
    BASELINE_NEURON_ID: str = Field(
        default="",
        description="ID of the rest-core neuron that owns baseline commits",
    )

    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="RT_CORE_API_", extra="ignore"
    )


core_api_config = CoreApiConfig()

__all__ = ["CoreApiConfig", "core_api_config"]
