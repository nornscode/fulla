"""Moving email to Trash as a confirm card (see confirm.py): the manager
proposes, the card names each message, and only the owner's Trash moves
them. Archiving and labels act at once; they are undone as easily. Trash
is undone too, for 30 days, but a wrong one is easy to miss, so it asks."""

from __future__ import annotations

from collections.abc import Callable

from fulla.confirm import Approval, Confirmation, ConfirmKind
from fulla.gmail import Gmail

KIND = "mail_trash"
SHOWN = 10  # messages listed on the card; the rest are counted


def payload(messages: list[dict], why: str) -> dict:
    """`messages`: id, sender, subject and date (as shown) of each."""
    return {"messages": messages, "why": why}


def render(p: dict) -> str:
    msgs = p["messages"]
    lines = [f"Move {len(msgs)} email{'s' if len(msgs) != 1 else ''} to Trash?"]
    if p.get("why"):
        lines.append(p["why"])
    lines.append("")
    for m in msgs[:SHOWN]:
        lines.append(f"• {m['date']} · {m['sender'] or '?'} · {m['subject'] or '(no subject)'}")
    if len(msgs) > SHOWN:
        lines.append(f"• and {len(msgs) - SHOWN} more")
    lines += ["", "Gmail keeps Trash for 30 days. Nothing moves until you choose Trash."]
    return "\n".join(lines)


def kind(gmail: Callable[[], Gmail | None]) -> ConfirmKind:
    def approve(conf: Confirmation) -> Approval:
        g = gmail()
        if g is None or not g.configured:
            return Approval(note="Not moved: Gmail isn't connected any more.")
        ids = [m["id"] for m in conf.payload["messages"]]
        try:
            moved = g.trash(ids)
        except OSError:
            raise  # Gmail could not be reached; the card stays to tap again
        except Exception as e:
            return Approval(note=f"Not moved: Gmail refused it ({type(e).__name__}).")
        missing = len(ids) - len(moved)
        note = f"Moved {len(moved)} to Trash."
        return Approval(note=note + (f" {missing} were already gone." if missing else ""))

    return ConfirmKind(name=KIND, render=render, approve=approve, approve_label="Trash")
