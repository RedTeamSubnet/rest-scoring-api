"""Settings for calls to internal services (rest-core-api and friends).

Env vars:
    RT_INS_API_KEY  (falls back to RT_INTERNAL_SERVICES_API_KEY)
    RT_INS_URL      (default http://localhost:8000/api/v1)
"""

import os

from pydantic import AnyHttpUrl, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class InternalServicesConfig(BaseSettings):
    API_KEY: str = Field(
        default=os.getenv("RT_INTERNAL_SERVICES_API_KEY", "default_api_key"),
        description="API key for internal services authentication",
    )
    API_URL: AnyHttpUrl = Field(
        default=AnyHttpUrl("http://localhost:8000/api/v1"),
        description="Full URL for internal services",
    )

    model_config = SettingsConfigDict(env_prefix="RT_INS_", extra="allow")


internal_services_config = InternalServicesConfig()

__all__ = ["InternalServicesConfig", "internal_services_config"]
