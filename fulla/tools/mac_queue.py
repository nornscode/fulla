"""Mac tasks queued while the Mac is off are runs, like reminders.

The Mac worker's tools exist in the catalog only while the Mac is connected,
and a tool call queued in Norns lives minutes, not a night with the lid shut.
So a task for an absent Mac becomes a run of the `fulla-mac-task` agent: it
sleeps on `wait`, which costs nothing, looks at its tool list again when it
wakes, and does the task the first time the `mac_` tools are there. The
manager never waits itself.
"""

# Module state is set by init() before any tool runs; it is None only before then.
# pyright: reportOptionalMemberAccess=false

from __future__ import annotations

import re
from pathlib import Path

from norns import NornsClient

from fulla.db import Database, RunIndex
from fulla.norns_api import run_gone
from fulla.tooldef import tool
from fulla.tools.clock import local_now

MAC_TASK_AGENT = "fulla-mac-task"
TERMINAL = {"completed", "failed", "error", "cancelled"}

_client: NornsClient | None = None
_index: RunIndex | None = None


def init(*, client: NornsClient, data_dir: Path):
    global _client, _index
    _client = client
    _index = RunIndex(Database.at(data_dir), "mac_task")


def known(run_id: int) -> bool:
    """Whether Fulla queued this run; the channel relays Mac task runs only if it did."""
    return _index is not None and _index.get(run_id) is not None


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "task"


@tool(side_effect=True)
def queue_for_mac(task: str) -> str:
    """Queue something for the owner's Mac to do when it is next connected: a Things to-do,
    an Apple reminder, a notification, an AppleScript action. Never an iMessage: draft
    that with `draft_imessage`. `task` is the instruction in the owner's words, with every detail the Mac tool
    will need. Only when no `mac_` tool is in your list; if one is, do it now instead."""
    queued_at = local_now()
    key = f"mac:{_slug(task)}:{int(queued_at.timestamp())}"
    result = _client.send_message(
        MAC_TASK_AGENT,
        f"Task: {task}\nQueued: {queued_at.isoformat(timespec='minutes')}",
        conversation_key=key,
    )
    _index.put(result.run_id, {"task": task, "queued_at": queued_at.isoformat(timespec="minutes")})
    return f"Queued for the Mac (run {result.run_id}): {task}"


@tool
def list_mac_queue() -> str:
    """Tasks waiting for the owner's Mac to come back, oldest first."""
    index = _index.items()
    if not index:
        return "Nothing queued for the Mac."
    lines, closed = [], []
    for run_id, entry in index:
        try:
            run = _client.get_run(int(run_id))
        except Exception as e:
            if run_gone(e):
                # No such run: it will never do the task. Said once, here, then off the list.
                lines.append(f"run {run_id}: {entry['task']} (queued {entry['queued_at']}, LOST: Norns no "
                             f"longer has this run, so it will never be done; it is off the list after this)")
                closed.append(run_id)
                continue
            lines.append(f"run {run_id}: {entry['task']} (queued {entry['queued_at']}, status unknown)")
            continue
        if run.status in TERMINAL:
            closed.append(run_id)
            continue
        lines.append(f"run {run_id}: {entry['task']} (queued {entry['queued_at']})")
    if closed:
        _index.remove(*closed)
    return "\n".join(lines) if lines else "Nothing queued for the Mac."


@tool(side_effect=True)
def drop_mac_task(run_id: int) -> str:
    """Cancel a queued Mac task by its run id (from `list_mac_queue`), when the owner no
    longer wants it done."""
    entry = _index.get(run_id)
    if entry is None:
        return f"No queued Mac task with run id {run_id}."
    try:
        _client.reply(run_id, "drop")
    except Exception as e:
        return f"Could not drop run {run_id}: {e}"
    _index.remove(run_id)
    return f"Dropped: {entry['task']}"
