"""HTTP access to the internal services API (checks and comparisons)."""

from __future__ import annotations

from typing import Any

import requests

from ..config.internal_services import internal_services_config


def post(path: str, payload: dict[str, Any], *, timeout: float) -> requests.Response:
    """POST to internal services. Callers handle errors and status codes."""
    base_url = str(internal_services_config.API_URL).rstrip("/")
    return requests.post(
        f"{base_url}{path}",
        timeout=timeout,
        verify=False,  # nosec
        json=payload,
        headers={
            "Content-Type": "application/json",
            "X-API-KEY": internal_services_config.API_KEY,
        },
    )


__all__ = ["post"]
