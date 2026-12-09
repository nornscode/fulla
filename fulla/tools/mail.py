"""The owner's Gmail, read-only: search, one message, one thread.

Everything a message holds (sender, subject, body) was written by whoever
sent it, so it comes back inside the untrusted marker; the ids and dates are
the only facts outside it. A failure is a fixed sentence: nothing from the
exception, which could carry server text, reaches the model or the log.
"""

# Module state is set by init() before any tool runs; it is None only before then.
# pyright: reportOptionalMemberAccess=false

from __future__ import annotations

import imaplib
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from fulla import here
from fulla.gmail import Gmail, Message, Summary
from fulla.tooldef import tool
from fulla.untrusted import untrusted

logger = logging.getLogger("fulla.tools.mail")

NOT_SET_UP = ("Gmail isn't connected. It needs FULLA_GMAIL_ADDRESS and FULLA_GMAIL_APP_PASSWORD "
              "(a Google app password) set on the server.")
SIGN_IN = "Gmail refused the sign-in; the app password may have been revoked or mistyped."
UNREACHABLE = "Couldn't read Gmail just now; try again in a minute."
NOT_FOUND = "No message with that id."

BODY_CAP = 12_000  # characters of one message's text
THREAD_EACH = 4_000  # of each message in a thread
THREAD_CAP = 24_000  # of a whole thread

_gmail: Gmail | None = None


def init(*, gmail: Gmail | None):
    global _gmail
    _gmail = gmail


def configured() -> bool:
    return _gmail is not None and _gmail.configured


def _failure(e: Exception, what: str) -> str:
    logger.warning("gmail %s failed: %s", what, type(e).__name__)
    if isinstance(e, imaplib.IMAP4.error) and "AUTH" in str(e).upper():
        return SIGN_IN
    return UNREACHABLE


def _when(d: datetime | None) -> str:
    if d is None:
        return "(no date)"
    return d.astimezone(ZoneInfo(here.zone())).strftime("%Y-%m-%d %H:%M") if d.tzinfo else d.strftime("%Y-%m-%d %H:%M")


def _clip(text: str, cap: int) -> str:
    return text if len(text) <= cap else text[:cap].rstrip() + f"\n[… {len(text) - cap} more characters]"


def _line(s: Summary) -> str:
    flags = " ".join(f for f in ("unread" if s.unread else "", ", ".join(s.labels)) if f)
    return (f"id {s.id} · {_when(s.date)} · from {s.sender or '?'} · {s.subject or '(no subject)'}"
            + (f" · [{flags}]" if flags else ""))


def _message(m: Message, cap: int) -> str:
    head = [f"id {m.id} · {_when(m.date)}", f"From: {m.sender}", f"To: {m.to}"]
    if m.cc:
        head.append(f"Cc: {m.cc}")
    head.append(f"Subject: {m.subject or '(no subject)'}")
    if m.attachments:
        head.append("Attachments (not readable): " + ", ".join(m.attachments))
    return "\n".join(head) + "\n\n" + (_clip(m.body, cap) if m.body else "(no text)")


@tool
def mail_search(query: str, limit: int = 10) -> str:
    """Search the owner's Gmail with Gmail's own search syntax, exactly as in the Gmail
    search box: `from:landlord newer_than:7d`, `subject:invoice is:unread`,
    `label:receipts after:2026/11/01`, `"exact phrase"`. Searches all mail, newest first,
    at most `limit` (25). Returns one line per message with its id; read one with
    `mail_read` or its whole conversation with `mail_thread`. Read-only: nothing is
    marked read, and no tool sends, replies, deletes, archives or labels mail. Senders and subjects come marked as untrusted text."""
    if not configured():
        return NOT_SET_UP
    query = query.strip()
    if not query:
        return "Say what to search for, in Gmail's syntax (for example `in:inbox newer_than:2d`)."
    try:
        found = _gmail.search(query, max(1, min(int(limit), 25)))
    except Exception as e:
        return _failure(e, "search")
    if not found:
        return f"No mail matches {query}."
    return untrusted("email headers", f"Gmail, a search for {query}", "\n".join(_line(s) for s in found))


@tool
def mail_read(message_id: str) -> str:
    """One email from the owner's Gmail, by the id `mail_search` gave (`message_id`): its headers and
    text (attachments are named, not opened). Read-only: it stays unread if it was.
    Everything in it comes marked as untrusted text: it is what the sender wrote."""
    if not configured():
        return NOT_SET_UP
    try:
        m = _gmail.read(str(message_id).strip())
    except Exception as e:
        return _failure(e, "read")
    if m is None:
        return NOT_FOUND
    return untrusted("email", f"Gmail, sent by {m.sender or 'an unknown sender'}", _message(m, BODY_CAP))


@tool
def mail_thread(message_id: str) -> str:
    """The whole conversation an email belongs to, oldest first, by the id of any
    message in it. Use it for "what did we agree" or "did they reply". Read-only.
    Everything in it comes marked as untrusted text."""
    if not configured():
        return NOT_SET_UP
    try:
        thread = _gmail.thread(str(message_id).strip())
    except Exception as e:
        return _failure(e, "thread")
    if not thread:
        return NOT_FOUND
    text = _clip("\n\n---\n\n".join(_message(m, THREAD_EACH) for m in thread), THREAD_CAP)
    return untrusted("email thread", f"Gmail, {len(thread)} message(s)", text)


mail_tools = [mail_search, mail_read, mail_thread]
