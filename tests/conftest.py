"""Shared fixtures for SEPTA API tests."""

from __future__ import annotations

import json
from typing import Any, Self

import pytest


class FakeResponse:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = body

    async def read(self) -> bytes:
        return self._body

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


class FakeSession:
    """Answers GETs by URL suffix; a value can be (status, body) or an exception."""

    def __init__(self) -> None:
        self.routes: dict[str, tuple[int, bytes] | Exception] = {}
        self.calls: list[tuple[str, dict[str, Any] | None]] = []

    def add(self, suffix: str, payload: Any, status: int = 200) -> None:
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.routes[suffix] = (status, body)

    def get(self, url: str, params: dict[str, Any] | None = None, **_: Any) -> FakeResponse:
        self.calls.append((url, params))
        for suffix, answer in self.routes.items():
            if url.endswith(suffix):
                if isinstance(answer, Exception):
                    raise answer
                return FakeResponse(*answer)
        raise AssertionError(f"unexpected request to {url}")

    def params_for(self, suffix: str) -> dict[str, Any] | None:
        return next(p for u, p in self.calls if u.endswith(suffix))


@pytest.fixture
def session() -> FakeSession:
    return FakeSession()
