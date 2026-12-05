"""Genie from the scoreboard: a question nobody polls to the end must not keep its place forever."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

import genie as geniemod
from genie import DatabricksGenie, GenieBusy


class FakeGenieApi:
    def __init__(self) -> None:
        self.asked = 0

    def start_conversation(self, space_id: str, question: str):
        self.asked += 1
        return SimpleNamespace(response=SimpleNamespace(conversation_id="c", message_id=f"m{self.asked}"))


def make_genie() -> tuple[DatabricksGenie, FakeGenieApi]:
    api = FakeGenieApi()
    g = DatabricksGenie.__new__(DatabricksGenie)  # without a WorkspaceClient
    g.space_id = "space"
    g._w = SimpleNamespace(genie=api)
    g._open = {}
    g._lock = geniemod.threading.Lock()
    return g, api


def test_abandoned_questions_free_their_place(monkeypatch):
    g, api = make_genie()
    now = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    g.ask("een")
    g.ask("twee")  # both tabs close without polling the answer
    with pytest.raises(GenieBusy):
        g.ask("drie")
    now[0] += DatabricksGenie.OPEN_TTL_S + 1
    assert g.ask("vier")["message_id"] == "m3"
    assert api.asked == 3
