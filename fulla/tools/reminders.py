"""Commitments are runs. Scheduling one starts a run of the reminder agent that
sleeps until it's due, asks, and closes when the owner says so.

The manager never waits on these itself: a parked run treats the next message
as its answer, so the thing that chats must not be the thing that sleeps.
"""

# Module state is set by init() before any tool runs; it is None only before then.
# pyright: reportOptionalMemberAccess=false

from __future__ import annotations

import logging
import re
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from norns import NornsClient

from fulla import here, zones
from fulla.db import Database, RunIndex
from fulla.norns_api import NornsApi, run_gone
from fulla.tooldef import tool

logger = logging.getLogger(__name__)

REMINDER_AGENT = "fulla-reminder"
TERMINAL = {"completed", "failed", "error", "cancelled"}
# A reminder still unanswered this long after it came due (or after the owner
# last answered it, for a snooze) has been let go: it closes on its own.
GIVE_UP_AFTER = timedelta(hours=24)
SWEEP_EVERY = 3600.0  # seconds between looks for reminders to give up on

_client: NornsClient | None = None
_api: NornsApi | None = None
_index: RunIndex | None = None
_tz = "UTC"


def init(*, client: NornsClient, data_dir: Path, timezone: str, api: NornsApi | None = None):
    """`api` is the REST client, for the one thing the SDK's cannot do: cancel a run."""
    global _client, _api, _index, _tz
    _client = client
    _api = api
    _index = RunIndex(Database.at(data_dir), "reminder")
    _tz = timezone


def known(run_id: int) -> bool:
    """Whether Fulla scheduled this run. The channel relays reminder runs only
    if it did; a run of the reminder agent started some other way is not Fulla's."""
    return _index is not None and _index.get(run_id) is not None


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "reminder"


@tool(side_effect=True)
def schedule_reminder(what: str, due_at: str, tz: str = "") -> str:
    """Schedule a reminder. `what` is the commitment in the owner's words; `due_at` is an
    ISO 8601 datetime (use `now` to work it out), read in the owner's timezone. When the
    owner names another zone ("11am PT", "3pm London time"), give the time as they said it
    and pass the zone as `tz`, an IANA name like America/Vancouver; never convert it
    yourself. Check the time in the reply. Returns the reminder's run id."""
    try:
        due = zones.parse(due_at, tz, ZoneInfo(here.zone(_tz)))
    except ValueError as e:
        return str(e)

    key = f"reminder:{_slug(what)}:{int(due.timestamp())}"
    result = _client.send_message(
        REMINDER_AGENT,
        f"What: {what}\nDue: {due.isoformat(timespec='minutes')}",
        conversation_key=key,
    )
    _index.put(result.run_id, {"what": what, "due_at": due.isoformat(timespec="minutes")})
    return f"Scheduled (run {result.run_id}): {what} at {zones.show(due, tz)}"


@tool
def list_reminders() -> str:
    """List open reminders: what, when, and whether each is sleeping or waiting for an answer.
    One marked LOST will never ask and is shown this once only."""
    index = _index.items()
    if not index:
        return "No open reminders."
    lines, closed = [], []
    for run_id, entry in index:
        try:
            run = _client.get_run(int(run_id))
        except Exception as e:
            if run_gone(e):
                # No such run: it can never ask. Said once, here, then off the list.
                logger.warning("reminder run %s (%s, due %s) is gone from Norns; dropping it",
                               run_id, entry["what"], entry["due_at"])
                lines.append(f"run {run_id}: {entry['what']} at {entry['due_at']} (LOST: Norns no longer "
                             f"has this run, so it will never ask; it is off the list after this)")
                closed.append(run_id)
                continue
            lines.append(f"run {run_id}: {entry['what']} at {entry['due_at']} (status unknown)")
            continue
        if run.status in TERMINAL:
            closed.append(run_id)
            continue
        state = "waiting for your answer" if run.status == "waiting" else "sleeping"
        lines.append(f"run {run_id}: {entry['what']} at {entry['due_at']} ({state})")
    if closed:
        _index.remove(*closed)
    return "\n".join(lines) if lines else "No open reminders."


@tool(side_effect=True)
def drop_reminder(run_id: int) -> str:
    """Close a reminder by its run id (from `list_reminders`), when the owner says it is
    done or no longer wanted. It stops asking."""
    entry = _index.get(run_id)
    if entry is None:
        return f"No open reminder with run id {run_id}."
    try:
        _api.cancel_run(run_id)  # False when Norns has no such run, which is closed enough
    except Exception as e:
        return f"Could not close run {run_id}: {e}"
    _index.remove(run_id)
    return f"Closed: {entry['what']}"


def _when(stamp: str) -> datetime | None:
    """An ISO 8601 time; one without a zone is UTC, as Norns writes them."""
    try:
        t = datetime.fromisoformat(stamp)
    except (ValueError, AttributeError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def give_up_stale(now: datetime | None = None) -> list[str]:
    """Close every reminder that has waited on the owner for GIVE_UP_AFTER
    past its due time, or past their last answer when they snoozed it. Nobody
    answering for a day is an answer: the moment has passed, and a question
    left open forever only clutters the runs. Returns what it closed. A
    reminder that is still asleep, or whose run Norns cannot speak for right
    now, is left alone."""
    now = now or datetime.now(UTC)
    closed = []
    for run_id, entry in _index.items():
        due = _when(entry.get("due_at", ""))
        if due is None or now - due < GIVE_UP_AFTER:
            continue
        try:
            if _client.get_run(int(run_id)).status != "waiting":
                continue
            answered = _when(_api.last_answer_at(int(run_id)))
            if answered is not None and now - answered < GIVE_UP_AFTER:
                continue
            _api.cancel_run(int(run_id))
        except Exception as e:
            if not run_gone(e):
                logger.warning("could not check reminder run %s for giving up: %s", run_id, e)
                continue
        _index.remove(run_id)
        logger.info("gave up on reminder run %s (%s, due %s): unanswered for %s",
                    run_id, entry["what"], entry["due_at"], GIVE_UP_AFTER)
        closed.append(entry["what"])
    return closed


def sweep_forever(stop: threading.Event | None = None, every: float = SWEEP_EVERY) -> None:
    """`give_up_stale` now and then every `every` seconds, until `stop` is set.
    Never raises: a failed sweep is tried again next time."""
    stop = stop or threading.Event()
    while True:
        try:
            give_up_stale()
        except Exception:
            logger.exception("reminder sweep failed; trying again later")
        if stop.wait(every):
            return
