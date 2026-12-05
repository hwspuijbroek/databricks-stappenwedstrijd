"""Shared for all tests: a local run, so no organizer code is needed (the app refuses without one otherwise)."""

import pytest


@pytest.fixture(autouse=True)
def _open_locally(monkeypatch):
    monkeypatch.setenv("ALLOW_OPEN", "true")
    monkeypatch.delenv("ORGANIZER_CODE", raising=False)
