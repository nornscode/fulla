"""The public Fulla's tools: strangers on the owner's site, through the norns-chat gateway.

`fulla-public` holds these and nothing else of Fulla's: no facts, calendar
details, reminders, machines, directives or soul. What it knows about the
owner is the public profile in its prompt and the owner's own site, read
here (`list_posts`, `read_post`, that site and no other).

Two things reach the owner, both capped and both marked as a stranger's words:
a note (`leave_note`), and a meeting request (`request_meeting`). A request
books a pending slot in Cal.com, on an event type that requires confirmation,
and starts a `fulla-meeting` run. That run parks on `ask_human`, which the
channel posts to the owner with Accept and Decline. When the owner answers,
`settle_meeting` reads the answer from the run's own event log (never from the
model), confirms or declines in Cal.com, and reports into the visitor's
conversation. The visitor sees it whenever they come back: the conversation
lives in Norns, and the meeting run waits there for as long as the owner
takes, across deploys.

Who the visitor is comes from the run: the conversation Norns says the run
belongs to, a `web:` key the gateway made. Never from a model argument.
"""

# Module state is set by init() before any tool runs; it is None only before then.
# pyright: reportOptionalMemberAccess=false

from __future__ import annotations

import html
import re
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx
from norns import NornsClient

from fulla import runctx, zones
from fulla.calcom import Calcom, CalcomError
from fulla.db import Database, RunIndex
from fulla.tooldef import tool
from fulla.untrusted import untrusted

PUBLIC_AGENT = "fulla-public"
MEETING_AGENT = "fulla-meeting"
VISITOR_PREFIX = "web:"
MAX_PAGE = 8000
POSTS_TTL = 3600
EMAIL = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[A-Za-z]{2,}$")
ACCEPT = {"accept", "accepted", "yes", "y", "ok", "okay", "sure", "confirm"}
DECLINE = {"decline", "declined", "no", "n", "reject", "nope"}
MEETING_PREFIX = "[meeting]"
DELIVERY_TRIES = 12  # at 10 s apart: two minutes for the visitor's conversation to be free

_client: NornsClient | None = None
_calcom: Calcom | None = None
_notes: RunIndex | None = None
_meetings: RunIndex | None = None
_tell: Callable[[str], None] = lambda _text: None  # a line to the owner, from Fulla's side
_site = ""
_tz = "UTC"
_owner = "the owner"
_notes_per_day = 10
_notes_per_visitor = 2
_http: httpx.Client | None = None
_posts: tuple[float, str] = (0.0, "")
_visitors: dict[int, str | None] = {}


def init(*, client: NornsClient, data_dir: Path, tell: Callable[[str], None], site_url: str, timezone: str, owner: str,
         calcom: Calcom | None = None, notes_per_day: int = 10, notes_per_visitor: int = 2,
         http: httpx.Client | None = None):
    global _client, _calcom, _notes, _meetings, _tell, _site, _tz, _owner, _notes_per_day
    global _notes_per_visitor, _http, _posts
    _client, _calcom, _tell = client, calcom, tell
    db = Database.at(data_dir)
    _notes, _meetings = RunIndex(db, "public_note"), RunIndex(db, "meeting")
    _site, _tz, _owner = site_url.rstrip("/"), timezone, owner
    _notes_per_day, _notes_per_visitor = notes_per_day, notes_per_visitor
    _http = http or httpx.Client(timeout=15, follow_redirects=True,
                                 headers={"user-agent": "fulla-public (+https://github.com/nornscode/fulla)"})
    _posts = (0.0, "")
    _visitors.clear()


def known(run_id: int) -> bool:
    """Whether Fulla started this meeting run. The channel posts a meeting
    run's question to the owner only if it did."""
    return _meetings is not None and _meetings.get(run_id) is not None


# ------------------------------------------------------------- who is asking


def _conversation_key(agent: str, run_id: int) -> str | None:
    run = _client.get_run(run_id)
    if run.conversation_id is None:
        return None
    for conv in _client.list_conversations(agent):
        if conv.id == run.conversation_id:
            return conv.key
    return None


def _visitor() -> str | None:
    """The visitor's conversation key, from the run Norns says this is."""
    run_id = runctx.current_run_id()
    if run_id is None:
        return None
    if run_id not in _visitors:
        try:
            key = _conversation_key(PUBLIC_AGENT, run_id)
        except Exception:
            return None
        _visitors[run_id] = key if key and key.startswith(VISITOR_PREFIX) else None
    return _visitors[run_id]


# ------------------------------------------------------------- the owner's site


class _Text(HTMLParser):
    SKIP = frozenset({"script", "style", "nav", "header", "footer", "svg", "noscript"})

    def __init__(self):
        super().__init__()
        self.out: list[str] = []
        self.skipping = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skipping += 1
        elif tag in ("p", "br", "li", "h1", "h2", "h3", "h4", "pre", "blockquote") and not self.skipping:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skipping:
            self.skipping -= 1

    def handle_data(self, data):
        if not self.skipping:
            self.out.append(data)


def _page_text(markup: str) -> str:
    parser = _Text()
    parser.feed(markup)
    text = re.sub(r"[ \t]+", " ", "".join(parser.out))
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def _on_site(url: str) -> str | None:
    """`url` (absolute, or a path on the site) if it is on the owner's site, else None."""
    if not _site:
        return None
    full = urljoin(_site + "/", url.strip())
    ours, theirs = urlparse(_site), urlparse(full)
    if theirs.scheme not in ("http", "https") or theirs.netloc != ours.netloc:
        return None
    return full


@tool
def list_posts() -> str:
    """List the posts on the owner's site, newest first: title, date, link and a line on each.
    Use it to find what they have written about something, then `read_post` to read one."""
    global _posts
    if not _site:
        return "There is no site to read."
    fetched_at, cached = _posts
    if cached and time.monotonic() - fetched_at < POSTS_TTL:
        return cached
    try:
        r = _http.get(f"{_site}/index.xml")
        r.raise_for_status()
        root = ET.fromstring(r.content)
    except (httpx.HTTPError, ET.ParseError):
        return "The site's post list could not be read just now."
    lines = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        date = (item.findtext("pubDate") or "").strip()[:16]
        desc = html.unescape(re.sub(r"<[^>]+>", "", item.findtext("description") or "")).strip()
        lines.append(f"- {title} ({date}) {link}" + (f"\n  {desc[:200]}" if desc else ""))
        if len(lines) >= 40:
            break
    out = "\n".join(lines) or "No posts found."
    _posts = (time.monotonic(), out)
    return out


@tool
def read_post(url: str) -> str:
    """Read one page of the owner's site, as text: a post's link from `list_posts`, or a path
    like /now/ or /cv/. Pages anywhere else are refused."""
    full = _on_site(url)
    if full is None:
        return f"Refused: only pages on {_site or 'the owner’s site'} can be read here."
    try:
        r = _http.get(full)
        r.raise_for_status()
    except httpx.HTTPError:
        return "That page could not be read."
    text = _page_text(r.text)
    if len(text) > MAX_PAGE:
        text = text[:MAX_PAGE] + "\n[…cut]"
    return f"{full}\n\n{text}"


# ------------------------------------------------------------- notes


def _today() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


@tool(side_effect=True)
def leave_note(note: str, from_name: str, reply_to: str = "") -> str:
    """Pass a note from this visitor to the owner. `note` in the visitor's words, `from_name`
    as they gave it, `reply_to` an email or handle if they want an answer. Only when they ask
    you to pass something on. The owner reads it later; never promise a reply."""
    visitor = _visitor()
    if visitor is None:
        return "Refused: notes can only be left from the site."
    note, from_name, reply_to = note.strip()[:2000], from_name.strip()[:100], reply_to.strip()[:200]
    if not note:
        return "Refused: the note is empty."
    if not from_name:
        return "Not sent: ask who it is from first."
    mine = _notes.items(scope=visitor)
    if len(mine) >= _notes_per_visitor:
        return "Not sent: this conversation has already left the most notes it can."
    today = _today()
    if sum(1 for _, e in _notes.items() if e.get("day") == today) >= _notes_per_day:
        return "Not sent: the owner has had all the notes they can take today. Suggest trying tomorrow."
    who = from_name + (f" ({reply_to})" if reply_to else "")
    _tell(f"📬 A note from {who}, left with Fulla on your site:\n"
          + untrusted("note", f"a visitor to your site, who says they are {who}", note))
    _notes.put(f"{visitor}:{len(mine) + 1}", {"day": today, "from": from_name, "reply_to": reply_to},
               scope=visitor)
    return "Sent to the owner."


# ------------------------------------------------------------- meetings


def _tz_or_default(tz: str) -> str:
    if tz:
        zones.zone(tz)  # ValueError for a bad one
        return tz
    return _tz


@tool
def find_times(days: int = 7, tz: str = "") -> str:
    """Free times the owner can meet over the next `days` (at most 14), from their booking
    calendar. `tz` is the visitor's IANA zone (America/Vancouver) if they said where they are;
    times come back in it. Offer two or three, not the whole list."""
    if _calcom is None:
        return "Meetings cannot be booked here."
    try:
        tz = _tz_or_default(tz)
    except ValueError as e:
        return str(e)
    try:
        slots = _calcom.slots(max(1, min(int(days), 14)), tz)
    except CalcomError:
        return "The owner's calendar could not be read just now."
    if not slots:
        return "No free times in that window."
    lines = []
    for day, starts in slots.items():
        shown = [datetime.fromisoformat(s).strftime("%H:%M") for s in starts[:8]]
        more = f" (+{len(starts) - 8} more)" if len(starts) > 8 else ""
        lines.append(f"{day}: {', '.join(shown)}{more}")
    return f"Free start times, in {tz}:\n" + "\n".join(lines)


def _pending_for(visitor: str) -> bool:
    return any(e.get("status") == "pending" for _, e in _meetings.items(scope=visitor))


@tool(side_effect=True)
def request_meeting(start: str, name: str, email: str, topic: str, tz: str = "") -> str:
    """Ask the owner to meet this visitor at `start`, one of the times `find_times` gave (ISO 8601,
    like 2026-12-10T14:00, read in `tz`, the visitor's IANA zone, or the owner's when empty).
    `name` and `email` are the visitor's, `topic` what they want to talk about in their words.
    The owner decides later; Cal.com emails the visitor either way. One request at a time."""
    if _calcom is None:
        return "Meetings cannot be booked here."
    visitor = _visitor()
    if visitor is None:
        return "Refused: meetings can only be requested from the site."
    name, email, topic = name.strip()[:100], email.strip()[:200], topic.strip()[:500]
    if not name or not EMAIL.match(email):
        return "Not requested: ask for their name and a valid email first."
    if not topic:
        return "Not requested: ask what they want to talk about."
    if _pending_for(visitor):
        return "Not requested: this visitor already has a request waiting on the owner."
    try:
        tz = _tz_or_default(tz)
        when = zones.parse(start, tz, zones.zone(tz))
    except ValueError as e:
        return str(e)
    try:
        free = _calcom.slots(1, tz, now=when.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC))
    except CalcomError:
        return "The owner's calendar could not be read just now."
    if not any(datetime.fromisoformat(s) == when for starts in free.values() for s in starts):
        return "Not requested: that time is not free. Check `find_times` again."
    try:
        booking = _calcom.book(when, name, email, tz, topic)
    except CalcomError:
        return "Not requested: the booking could not be made just now."

    shown = zones.show(when.astimezone(zones.zone(_tz)), tz)
    question = (f"Meeting request from {name} <{email}>, {shown}.\n"
                + untrusted("topic", f"a visitor to your site, who says they are {name}", topic)
                + "\nAccept or decline? A note instead of either declines, and goes to them as the reason.")
    key = f"{visitor}/meeting-{booking.uid[:12]}"
    result = _client.send_message(MEETING_AGENT, f"Question:\n{question}", conversation_key=key)
    _meetings.put(result.run_id, {"uid": booking.uid, "visitor": visitor, "name": name, "email": email,
                                  "start": when.isoformat(), "tz": tz, "status": "pending"}, scope=visitor)
    return (f"Requested {zones.show(when)}. The owner will accept or decline; Cal.com emails "
            f"{email} either way, and the answer will show up here too.")


def _answer(run_id: int) -> str | None:
    """The owner's answer to this run's question, from its event log: Norns
    records it as the `ask_human` call's result, however it came (a typed
    reply, a reaction, a button)."""
    answers = [e.payload.get("content") for e in _client.get_events(run_id)
               if e.event_type == "tool_result" and e.payload.get("name") == "ask_human"
               and not e.payload.get("is_error")]
    answers = [a for a in answers if isinstance(a, str)]
    return answers[-1].strip() if answers else None


def _deliver(visitor: str, text: str) -> bool:
    """Into the visitor's conversation, as a message the public agent answers."""
    for _ in range(DELIVERY_TRIES):
        try:
            _client.send_message(PUBLIC_AGENT, f"{MEETING_PREFIX} {text}", conversation_key=visitor)
            return True
        except httpx.HTTPStatusError as e:
            if e.response.status_code != 409:
                return False
        except httpx.HTTPError:
            return False
        time.sleep(10)
    return False


@tool(side_effect=True)
def settle_meeting() -> str:
    """After the owner has answered your question: carry out their answer (confirm or decline the
    booking) and tell the visitor. Takes nothing; it reads the answer itself."""
    run_id = runctx.current_run_id()
    entry = _meetings.get(run_id) if run_id is not None else None
    if entry is None or _calcom is None:
        return "Refused: this is not a meeting request Fulla made."
    if entry.get("status") != "pending":
        return f"Already settled: {entry.get('status')}."
    answer = _answer(run_id)  # pyright: ignore[reportArgumentType]
    if answer is None:
        return "Refused: the owner has not answered yet. Ask them first with `ask_human`."
    when = zones.show(datetime.fromisoformat(entry["start"]).astimezone(zones.zone(entry.get("tz") or _tz)))
    word = answer.lower().strip(" .!")
    try:
        current = _calcom.get(entry["uid"]).status
        if current == "accepted" or (current == "pending" and word in ACCEPT):
            if current == "pending":
                _calcom.confirm(entry["uid"])
            status, report = "accepted", (f"{_owner} accepted the meeting on {when}. Cal.com has sent "
                                          f"the invite to {entry['email']}.")
        elif current in ("rejected", "cancelled"):
            status, report = current, f"The meeting on {when} is off ({current})."
        else:
            reason = "" if word in DECLINE else answer[:300]
            _calcom.decline(entry["uid"], reason)
            status = "declined"
            report = f"{_owner} can't make {when}." + (f" Their note: {reason}" if reason else "")
    except CalcomError:
        return "The booking could not be updated in Cal.com just now. Try `settle_meeting` again in a minute."
    entry["status"] = status
    _meetings.put(run_id, entry, scope=entry["visitor"])  # pyright: ignore[reportArgumentType]
    told = _deliver(entry["visitor"], report)
    return f"Settled: {status}. " + ("The visitor was told." if told else "The visitor could not be told.")
