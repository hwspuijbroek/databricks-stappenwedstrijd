"""Questions to Genie from the leaderboard, through the Genie Conversation API.

The app asks with its own service principal (app resource genie_space, CAN_RUN) and
shows what Genie answered: the text, a small table, and the SQL Genie wrote, so the
answer is never a black box. A question takes seconds to a minute, so the page starts
it and then polls for the result.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Protocol

log = logging.getLogger("stappen.genie")

MAX_ROWS = 20
DONE = {"COMPLETED", "FAILED", "CANCELLED", "QUERY_RESULT_EXPIRED"}


class GenieAsker(Protocol):
    def ask(self, question: str) -> dict: ...
    def answer(self, conversation_id: str, message_id: str) -> dict: ...


class GenieBusy(Exception):
    """Too many questions at the same time."""


class DatabricksGenie:
    MAX_OPEN = 2  # Genie answers a few questions at a time; more would only queue
    OPEN_TTL_S = 180  # a question nobody polls to the end (tab closed, page reloaded) frees its place after this

    def __init__(self, space_id: str) -> None:
        from databricks.sdk import WorkspaceClient

        self.space_id = space_id
        self._w = WorkspaceClient()
        self._open: dict[str, float] = {}  # message_id -> when it was asked
        self._lock = threading.Lock()

    def ask(self, question: str) -> dict:
        with self._lock:
            now = time.monotonic()
            self._open = {m: t for m, t in self._open.items() if now - t < self.OPEN_TTL_S}
            if len(self._open) >= self.MAX_OPEN:
                raise GenieBusy()
            wait = self._w.genie.start_conversation(self.space_id, question)
            ids = {"conversation_id": wait.response.conversation_id, "message_id": wait.response.message_id}
            self._open[ids["message_id"]] = now
        return ids

    def answer(self, conversation_id: str, message_id: str) -> dict:
        msg = self._w.genie.get_message(self.space_id, conversation_id, message_id)
        status = msg.status.value if msg.status else "SUBMITTED"
        out: dict = {
            "status": status,
            "text": None,
            "sql": None,
            "description": None,
            "columns": [],
            "rows": [],
            "error": None,
        }
        if status not in DONE:
            return out
        with self._lock:
            self._open.pop(message_id, None)
        if msg.error or status != "COMPLETED":
            # The raw error is for the log; the scoreboard shows a sentence people can read.
            log.warning("Genie %s: %s", status, getattr(msg.error, "error", None) or msg.error)
            out["error"] = (
                "Genie kon deze vraag niet beantwoorden. Probeer een andere vraag."
                if status == "FAILED"
                else "Het antwoord van Genie is niet meer beschikbaar."
            )
        for att in msg.attachments or []:
            if att.text and att.text.content and not out["text"]:
                out["text"] = att.text.content
            if att.query and att.query.query and not out["sql"]:
                out["sql"] = att.query.query
                out["description"] = att.query.description
                try:
                    res = self._w.genie.get_message_attachment_query_result(
                        self.space_id, conversation_id, message_id, att.attachment_id
                    )
                    sr = res.statement_response
                    out["columns"] = [c.name for c in sr.manifest.schema.columns] if sr and sr.manifest else []
                    out["rows"] = ((sr.result.data_array if sr and sr.result else None) or [])[:MAX_ROWS]
                except Exception as exc:  # noqa: BLE001 - show the text and SQL even without rows
                    log.warning("Genie result for %s failed: %s", message_id, exc)
        return out


class FakeGenie:
    """For tests and a local run: answers at once, with a table."""

    def __init__(self) -> None:
        self.questions: list[str] = []

    def ask(self, question: str) -> dict:
        self.questions.append(question)
        return {"conversation_id": "c1", "message_id": f"m{len(self.questions)}"}

    def answer(self, conversation_id: str, message_id: str) -> dict:
        return {
            "status": "COMPLETED",
            "text": "Unit Blauw heeft de laatste ronde gewonnen met 412 stappen.",
            "sql": "SELECT wedstrijdcijfers.Ronde, wedstrijdcijfers.Starttijd, wedstrijdcijfers.Unit, MEASURE(wedstrijdcijfers.Stappen) AS stappen FROM wedstrijdcijfers WHERE wedstrijdcijfers.Telt_als_unit AND NOT wedstrijdcijfers.Ronde_loopt_nog GROUP BY ALL ORDER BY wedstrijdcijfers.Starttijd DESC, stappen DESC LIMIT 1",
            "description": "De unit met de meeste stappen in de laatste ronde.",
            "columns": ["Ronde", "Unit", "stappen"],
            "rows": [["7", "Blauw", "412"]],
            "error": None,
        }
