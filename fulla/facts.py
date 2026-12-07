"""The facts store: things you told Fulla, a table in `fulla.db`."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from fulla.db import Database, Table


@dataclass
class Fact:
    id: int
    text: str
    created_at: str


class FactStore:
    def __init__(self, db: Database):
        self._table = Table(db, "facts", Fact)

    def add(self, text: str) -> Fact:
        return self._table.insert(text=text.strip(), created_at=datetime.now(UTC).isoformat())

    def remove(self, fact_id: int) -> bool:
        return self._table.delete(fact_id)

    def all(self) -> list[Fact]:
        return self._table.all()

    def search(self, query: str) -> list[Fact]:
        """Every fact containing every word of the query, case-insensitive."""
        words = [w.lower() for w in query.split() if w.strip()]
        facts = self.all()
        if not words:
            return facts
        return [f for f in facts if all(w in f.text.lower() for w in words)]
