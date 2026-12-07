"""Standing instructions: how the owner wants Fulla to behave, from now on.

A fact is something the owner told Fulla about the world. A directive is
something they told it about itself: act like my manager, give me hard
feedback, never suggest mornings. Directives are rendered into the system
prompt, so they are in front of the model on every turn without being
recalled, and they can be changed from chat.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from fulla.db import Database, Table


@dataclass
class Directive:
    id: int
    text: str
    created_at: str


class DirectiveStore:
    def __init__(self, db: Database):
        self._table = Table(db, "directives", Directive)

    def add(self, text: str) -> Directive:
        return self._table.insert(text=text.strip(), created_at=datetime.now(UTC).isoformat())

    def remove(self, directive_id: int) -> bool:
        return self._table.delete(directive_id)

    def all(self) -> list[Directive]:
        return self._table.all()

    def render(self) -> str:
        """The prompt section. Numbered so the owner can refer to one by id."""
        items = self.all()
        if not items:
            return "(none yet)"
        return "\n".join(f"{d.id}. {d.text}" for d in items)
