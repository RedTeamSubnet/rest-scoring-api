"""In-memory stand-ins for every HTTP service the scorer talks to.

Requests are intercepted below ``requests``, so the real clients (URLs, headers,
paging, error handling) run in the tests. No network access is needed.

    FakeCoreApi     rest-core-api: stores what the scorer writes
    FakeService     canned replies: internal services, challenge, miner
    FakeHttp        routes each request to one of the above by host
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import requests


@dataclass(frozen=True)
class Call:
    """One HTTP request made by the code under test."""

    method: str
    path: str
    query: dict[str, list[str]]
    headers: dict[str, str]
    json: Any


Reply = tuple[int, Any]


class FakeService:
    """Replies with whatever the test registered for a method and path."""

    def __init__(self) -> None:
        self.calls: list[Call] = []
        self._replies: dict[tuple[str, str], Reply] = {}

    def reply(self, method: str, path: str, body: Any = None, status: int = 200):
        """Set the reply. ``body`` may be an exception to raise, or fn(call) -> body."""
        self._replies[(method, path)] = (status, body)

    def calls_to(self, path: str) -> list[Call]:
        return [call for call in self.calls if call.path == path]

    def handle(self, call: Call) -> Reply:
        self.calls.append(call)
        status, body = self._replies[(call.method, call.path)]
        if isinstance(body, Exception):
            raise body
        return status, body(call) if callable(body) else body


class FakeCoreApi(FakeService):
    """Small in-memory rest-core-api with its uniqueness rules."""

    UNIQUE = {
        "commit-results": ("commit_id",),
        "commit-validation-outputs": ("commit_result_id", "check_name"),
        "commit-comparisons": ("source_commit_id", "target_commit_id"),
        "commit-files": ("commit_id", "role"),
        "commit-outputs": ("commit_id", "filename"),
    }
    NOT_FILTERS = {"skip", "limit", "expands", "include_data"}

    def __init__(self, api_key: str) -> None:
        super().__init__()
        self.api_key = api_key
        self.tables: dict[str, list[dict]] = {}

    def add(self, table: str, **row: Any) -> dict:
        rows = self.tables.setdefault(table, [])
        row.setdefault("id", f"{table}-{len(rows) + 1}")
        rows.append(row)
        return row

    def rows(self, table: str, **filters: Any) -> list[dict]:
        return [
            row
            for row in self.tables.get(table, [])
            if all(row.get(key) == value for key, value in filters.items())
        ]

    def commit_states(self, commit_id: str) -> list[str]:
        """States written to a commit, in order."""
        return [
            call.json["state"]
            for call in self.calls_to(f"/commits/{commit_id}")
            if call.method == "PUT"
        ]

    def handle(self, call: Call) -> Reply:
        if (call.method, call.path) in self._replies:
            return super().handle(call)
        self.calls.append(call)
        if call.headers.get("X-API-KEY") != self.api_key:
            return 401, {"message": "Unauthorized"}

        table, _, row_id = call.path.strip("/").partition("/")
        if row_id:
            row = next(iter(self.rows(table, id=row_id)), None)
            if row is None:
                return 404, {"message": "Not found"}
            if call.method in {"PUT", "PATCH"}:
                row.update(call.json)
            return 200, {"data": row}
        if call.method == "POST":
            unique = self.UNIQUE.get(table)
            if unique and self.rows(table, **{key: call.json[key] for key in unique}):
                return 409, {"message": "Already exists"}
            return 201, {"data": self.add(table, **call.json)}
        return 200, {"data": self._list(table, call.query)}

    def _list(self, table: str, query: dict[str, list[str]]) -> list[dict]:
        filters = {k: v[0] for k, v in query.items() if k not in self.NOT_FILTERS}
        rows = [dict(row) for row in self.rows(table, **filters)]
        if "commit_result" in query.get("expands", []):
            for row in rows:
                results = self.rows("commit-results", commit_id=row["id"])
                row["commit_result"] = dict(results[0]) if results else None
        skip = int(query.get("skip", ["0"])[0])
        limit = int(query.get("limit", ["100"])[0])
        end = skip + limit
        return rows[skip:end]


class FakeHttp:
    """Replacement for ``HTTPAdapter.send`` that routes by scheme://host:port/prefix."""

    def __init__(self) -> None:
        self.services: dict[str, FakeService] = {}
        self.unexpected: list[str] = []

    def mount(self, base_url: str, service: FakeService) -> None:
        self.services[base_url.rstrip("/")] = service

    def send(self, request: requests.PreparedRequest) -> requests.Response:
        request_url = request.url or ""
        for base_url, service in self.services.items():
            if not request_url.startswith(f"{base_url}/"):
                continue
            url = urlsplit(request_url.removeprefix(base_url))
            call = Call(
                method=request.method or "",
                path=url.path,
                query=parse_qs(url.query),
                headers={key: str(value) for key, value in request.headers.items()},
                json=json.loads(cast(bytes, request.body)) if request.body else None,
            )
            try:
                status, body = service.handle(call)
            except KeyError:
                break
            return self._response(request, status, body)
        # The scorer catches most exceptions, so the fixture reports these later.
        self.unexpected.append(f"{request.method} {request.url}")
        raise requests.ConnectionError(f"No fake reply for {request.url}")

    @staticmethod
    def _response(request, status: int, body: Any) -> requests.Response:
        response = requests.Response()
        response.status_code = status
        response.url = request.url
        response.request = request
        response.encoding = "utf-8"
        text = body if isinstance(body, str) else json.dumps(body)
        response._content = text.encode()
        return response
