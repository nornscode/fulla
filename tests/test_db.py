"""The records in fulla.db: written by many threads at once, and imported once from the JSON files."""

import json
import threading

import pytest

from fulla.db import Database, RunIndex
from fulla.directives import DirectiveStore
from fulla.facts import FactStore
from fulla.feedback import FeedbackStore
from fulla.gaps import GapStore
from fulla.groups import GroupStore


def test_a_remember_and_a_forget_in_one_turn_leave_both_done(tmp_path):
    """2026-12-04: the model sent `forget #67` and `remember` in one turn, the
    SDK ran them on two threads, both wrote facts.json through the same tmp
    file, and the file was left unreadable. Fulla could not start for three days."""
    store = FactStore(Database.at(tmp_path))
    for i in range(70):
        store.add(f"fact {i}")
    barrier = threading.Barrier(20)

    def forget(fact_id):
        barrier.wait()
        store.remove(fact_id)

    def remember(text):
        barrier.wait()
        store.add(text)

    threads = [threading.Thread(target=forget, args=(i,)) for i in range(1, 11)]
    threads += [threading.Thread(target=remember, args=(f"new {i}",)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    again = FactStore(Database(tmp_path / "fulla.db"))
    texts = [f.text for f in again.all()]
    assert len(texts) == 70 and not any(t in texts for t in (f"fact {i}" for i in range(10)))
    assert all(f"new {i}" in texts for i in range(10))
    assert len({f.id for f in again.all()}) == 70


def test_the_feedback_cli_and_the_server_do_not_lose_each_others_writes(tmp_path):
    """`fulla-feedback` is another process with its own connection; each used to
    rewrite the whole file from the copy it loaded at start."""
    server = FeedbackStore(Database.at(tmp_path))
    cli = FeedbackStore(Database(tmp_path / "fulla.db"))
    first = server.add("Too long.", "a reply")
    cli.resolve(first.id, "prompt", "trimmed")
    server.add("Wrong zone.", "a reminder")
    assert [(f.id, f.outcome) for f in cli.all()] == [(1, "prompt"), (2, None)]
    assert server.get(1).note == "trimmed"  # pyright: ignore[reportOptionalMemberAccess]


def test_a_groups_facts_keep_the_last_two_hundred(tmp_path, monkeypatch):
    from fulla import groups as groups_mod
    monkeypatch.setattr(groups_mod, "FACTS_MAX", 3)
    store = GroupStore(tmp_path / "groups")
    monkeypatch.setattr(store, "_must", lambda group_id: None)
    for i in range(5):
        assert store.remember("g1", f"fact {i}") is None
    store.remember("g2", "theirs")
    assert [f["text"] for f in store.facts("g1")] == ["fact 2", "fact 3", "fact 4"]
    assert [f["text"] for f in store.facts("g2")] == ["theirs"]


def _legacy(tmp_path):
    (tmp_path / "facts.json").write_text(json.dumps([
        {"id": 3, "text": "starter in the fridge", "created_at": "2026-10-01T00:00:00+00:00"},
        {"id": 9, "text": "mum 1961-07-15", "created_at": "2026-10-02T00:00:00+00:00"}]))
    (tmp_path / "directives.json").write_text(json.dumps([
        {"id": 2, "text": "Be brief.", "created_at": "2026-10-01T00:00:00+00:00"}]))
    (tmp_path / "feedback.json").write_text(json.dumps([
        {"id": 1, "text": "Too long.", "context": "a reply", "created_at": "2026-10-01T00:00:00+00:00",
         "resolved_at": None, "outcome": None, "note": None}]))  # written before shipped existed
    (tmp_path / "gaps.json").write_text(json.dumps([
        {"id": 4, "asked": ["see my photo", "look at this"], "missing": "vision",
         "created_at": "2026-10-01T00:00:00+00:00", "last_asked_at": "2026-10-03T00:00:00+00:00",
         "rung": 6, "proposal": "image blocks", "proposed_at": "2026-10-04T00:00:00+00:00",
         "resolved_at": None, "note": None, "from_feedback": [7], "shipped": None, "shipped_at": None}]))
    (tmp_path / "reminders.json").write_text(json.dumps({
        "220": {"what": "call Sam", "due_at": "2026-10-16T14:00-04:00"},
        "205": {"what": "slides", "due_at": "2026-10-17T09:00-07:00"}}))
    (tmp_path / "followups.json").write_text(json.dumps({"300": {"what": "look", "due_at": "x", "key": "k"}}))
    (tmp_path / "mac_queue.json").write_text("{}")
    (tmp_path / "group_reminders.json").write_text(json.dumps({"71": {"what": "call", "parent": 10}}))
    g = tmp_path / "groups" / "ab12"
    g.mkdir(parents=True)
    (g / "group.json").write_text("{}")
    (g / "reminders.json").write_text(json.dumps({"70": {"what": "leave", "parent": 9}}))
    (g / "facts.json").write_text(json.dumps([{"text": "standup at 10", "at": "2026-10-01T00:00:00+00:00"}]))


def test_the_json_files_are_imported_once_with_their_ids_and_set_aside(tmp_path):
    _legacy(tmp_path)
    db = Database.at(tmp_path)

    facts = FactStore(db)
    assert [(f.id, f.text) for f in facts.all()] == [(3, "starter in the fridge"), (9, "mum 1961-07-15")]
    assert facts.add("new").id == 10
    assert DirectiveStore(db).render() == "2. Be brief."
    assert FeedbackStore(db).get(1).shipped is None  # pyright: ignore[reportOptionalMemberAccess]
    gap = GapStore(db).get(4)
    assert gap.asked == ["see my photo", "look at this"] and gap.from_feedback == [7] and gap.count == 2  # pyright: ignore[reportOptionalMemberAccess]
    assert [r for r, _ in RunIndex(db, "reminder").items()] == ["220", "205"]  # the file's order
    assert RunIndex(db, "followup").get(300)["key"] == "k"  # pyright: ignore[reportOptionalSubscript]
    assert RunIndex(db, "mac_task").items() == []
    group_reminders = RunIndex(db, "group_reminder")
    assert group_reminders.scope_of(70) == "ab12" and group_reminders.scope_of(71) == ""
    assert GroupStore(tmp_path / "groups").facts("ab12")[0]["text"] == "standup at 10"

    assert not (tmp_path / "facts.json").exists() and (tmp_path / "facts.json.imported").exists()
    assert (tmp_path / "groups" / "ab12" / "reminders.json.imported").exists()
    assert (tmp_path / "groups" / "ab12" / "group.json").exists()  # not a list; stays

    Database(tmp_path / "fulla.db")  # opened again: nothing doubled
    assert len(FactStore(db).all()) == 3 and len(RunIndex(db, "reminder").items()) == 2


def test_an_import_cut_off_before_the_rename_is_not_done_twice(tmp_path):
    (tmp_path / "facts.json").write_text(json.dumps([{"id": 1, "text": "a", "created_at": "t"}]))
    Database.at(tmp_path)
    (tmp_path / "facts.json.imported").rename(tmp_path / "facts.json")  # as if killed after the commit
    Database(tmp_path / "fulla.db")
    assert len(FactStore(Database.at(tmp_path)).all()) == 1
    assert (tmp_path / "facts.json.imported").exists()


def test_an_unreadable_json_file_stops_the_start_and_says_which(tmp_path):
    (tmp_path / "facts.json").write_text('[{"id": 1, "text": "a", "created_at": "t"}]\n  {"id": 2}\n]')
    with pytest.raises(RuntimeError, match="facts.json is not valid JSON"):
        Database(tmp_path / "fulla.db")
    assert (tmp_path / "facts.json").exists()
