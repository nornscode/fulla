"""The owner's Gmail over IMAP with a Google app password: read, and filed.

An app password opens the whole mailbox, so what Fulla may do is held here,
in code. Reading opens the mailbox with EXAMINE through `ReadOnlyIMAP`, which
refuses every command but the handful reading takes (no STORE, COPY, MOVE,
APPEND, EXPUNGE, no SELECT) and any fetch that would mark a message read.
Filing (archive, labels, read/unread, Trash) goes through `MailboxIMAP`, which
adds only SELECT, a UID STORE of labels or of the \\Seen and \\Flagged flags,
and a UID MOVE into Trash. Nothing can expunge, append, copy, create or
delete a folder, or set \\Deleted, so nothing is ever gone for good: Trash
keeps a message for 30 days. The password lives only
in this object: it is not in its repr, never logged, and never in what a tool
returns; a failure is reported by type alone.

Search is Gmail's own syntax (`from:landlord newer_than:7d`) through Gmail's
X-GM-RAW extension, over All Mail, found by its \\All flag since the name is
localised. A message is named by its X-GM-MSGID, which stays the same in every
folder and across sessions; a thread by X-GM-THRID.
"""

from __future__ import annotations

import email
import email.policy
import imaplib
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from email.message import EmailMessage
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser

logger = logging.getLogger("fulla.gmail")

HOST = "imap.gmail.com"
TIMEOUT = 30

# The IMAP commands reading takes. Anything else raises before it is sent.
_ALLOWED = frozenset({"CAPABILITY", "LOGIN", "LIST", "EXAMINE", "UID", "LOGOUT", "NOOP"})
_ALLOWED_UID = frozenset({"SEARCH", "FETCH"})
# A fetch of BODY[...] (not BODY.PEEK[...]) or RFC822 / RFC822.TEXT sets \Seen.
_MARKS_READ = re.compile(r"BODY\[|RFC822(?!\.SIZE|\.HEADER)", re.IGNORECASE)
# What filing adds: a STORE may change labels, or the read and star flags.
_STORE_ITEM = re.compile(r"[+-](?:FLAGS|X-GM-LABELS)$", re.IGNORECASE)
_STORE_FLAGS = frozenset({"\\SEEN", "\\FLAGGED"})


class Refused(Exception):
    """A command `ReadOnlyIMAP` will not send."""


class ReadOnlyIMAP(imaplib.IMAP4_SSL):
    """IMAP that can only read. Every command imaplib sends passes through
    `_command`, so the check there covers every method, `select` included
    (readonly=False would send SELECT, which is refused)."""

    allowed = _ALLOWED
    allowed_uid = _ALLOWED_UID
    move_to: str | None = None  # the one folder a UID MOVE may go to (MailboxIMAP's Trash)

    def _command(self, name, *args):
        name = name.upper()
        if name not in self.allowed:
            raise Refused(name)
        if name == "UID":
            sub = str(args[0]).upper() if args else ""
            if sub not in self.allowed_uid:
                raise Refused(f"UID {sub}")
            if sub == "FETCH" and _MARKS_READ.search(" ".join(str(a) for a in args[1:])):
                raise Refused("a fetch that marks the message read")
            if sub == "STORE":
                _check_store(args[2:])
            if sub == "MOVE" and (self.move_to is None or len(args) != 3 or str(args[2]) != self.move_to):
                raise Refused("a move anywhere but Trash")
        return super()._command(name, *args)  # pyright: ignore[reportAttributeAccessIssue]


class MailboxIMAP(ReadOnlyIMAP):
    """IMAP that can file mail as well as read it: SELECT, labels and the read
    and star flags by UID STORE, and UID MOVE into Trash only (`move_to`)."""

    allowed = _ALLOWED | {"SELECT"}
    allowed_uid = _ALLOWED_UID | {"STORE", "MOVE"}


def _check_store(args: tuple) -> None:
    """A STORE changes labels, or \\Seen and \\Flagged, and nothing else
    (\\Deleted with an expunge would delete for good)."""
    if len(args) != 2 or not _STORE_ITEM.match(str(args[0])):
        raise Refused("STORE of anything but labels or flags")
    if str(args[0]).upper().endswith("FLAGS"):
        flags = str(args[1]).strip("()").upper().split()
        if not flags or not set(flags) <= _STORE_FLAGS:
            raise Refused("STORE of a flag but \\Seen or \\Flagged")


@dataclass
class Summary:
    id: str  # X-GM-MSGID
    thread: str  # X-GM-THRID
    date: datetime | None
    sender: str
    to: str
    subject: str
    labels: list[str]
    unread: bool


@dataclass
class Message(Summary):
    cc: str = ""
    body: str = ""
    attachments: list[str] = field(default_factory=list)


class _Text(HTMLParser):
    """An HTML part as plain text: the words, no tags, scripts or styles."""

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self._skip += 1
        elif tag in ("br", "p", "div", "tr", "li", "h1", "h2", "h3"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    parser = _Text()
    parser.feed(html)
    text = "".join(parser.parts)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def body_text(msg: EmailMessage) -> tuple[str, list[str]]:
    """The message's readable text (plain if it has it, else its HTML as text)
    and the names of its attachments."""
    attachments = [p.get_filename() or p.get_content_type() for p in msg.iter_attachments()] \
        if msg.is_multipart() else []
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return "", attachments
    try:
        content = part.get_content()
    except (LookupError, UnicodeDecodeError):
        payload = part.get_payload(decode=True)
        content = payload.decode("utf-8", "replace") if isinstance(payload, bytes) else ""
    if not isinstance(content, str):
        return "", attachments
    if part.get_content_type() == "text/html":
        content = html_to_text(content)
    return content.strip(), attachments


def _quote(text: str) -> str:
    """An IMAP quoted string."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


_ALL = re.compile(rb'\((?P<flags>[^)]*)\) (?:"[^"]*"|NIL) (?P<name>.+)$')
_META = {
    "msgid": re.compile(rb"X-GM-MSGID (\d+)"),
    "thrid": re.compile(rb"X-GM-THRID (\d+)"),
}
_FLAGS = re.compile(rb"FLAGS \(([^)]*)\)")
_LABELS = re.compile(rb"X-GM-LABELS \(((?:[^()\"]|\"(?:[^\"\\]|\\.)*\")*)\)")
_LABEL = re.compile(rb'"((?:[^"\\]|\\.)*)"|(\S+)')


def _special(lines: list, flag: bytes) -> str | None:
    for line in lines:
        if not isinstance(line, bytes):
            continue
        m = _ALL.match(line)
        if m and flag in m["flags"].lower().split():
            return m["name"].decode("utf-8", "replace")
    return None


def all_mail(lines: list) -> str | None:
    """The All Mail folder's name, from a LIST response, by its \\All flag,
    quoted as the server sent it, ready to pass back."""
    return _special(lines, b"\\all")


def trash(lines: list) -> str | None:
    """The Trash folder's name, by its \\Trash flag, as `all_mail`."""
    return _special(lines, b"\\trash")


# Gmail's own labels, by the names the owner uses, as X-GM-LABELS spells them.
SYSTEM_LABELS = {"inbox": "\\Inbox", "starred": "\\Starred", "important": "\\Important"}
# Not labels a tool may set or clear: Trash goes through `trash`, and the rest
# are Gmail's folders, not the owner's.
_NOT_LABELS = frozenset({"trash", "bin", "spam", "junk", "sent", "sent mail", "draft", "drafts", "all mail",
                         "chats", "scheduled", "snoozed"})


def label_arg(name: str) -> str:
    """A label for X-GM-LABELS: Gmail's own by name, the owner's quoted.
    Raises ValueError for one a tool may not touch."""
    name = name.strip()
    key = name.lower()
    if key in SYSTEM_LABELS:
        return SYSTEM_LABELS[key]
    if not name or key in _NOT_LABELS or name.startswith(("\\", "[")):
        raise ValueError(f"not a label Fulla sets: {name!r}")
    if not name.isascii() or any(c in name for c in "\r\n\0"):
        raise ValueError(f"only plain ASCII label names: {name!r}")
    return _quote(name)


def _labels(meta: bytes) -> list[str]:
    m = _LABELS.search(meta)
    if not m:
        return []
    out = []
    for q, bare in _LABEL.findall(m.group(1)):
        label = (q.replace(b'\\"', b'"').replace(b"\\\\", b"\\") if q else bare).decode("utf-8", "replace")
        if label:
            out.append(label.lstrip("\\"))
    return out


def _header(msg: EmailMessage, name: str) -> str:
    try:
        return str(msg.get(name, "") or "").strip()
    except Exception:  # a malformed header must not cost the whole message
        return ""


def _date(msg: EmailMessage) -> datetime | None:
    raw = _header(msg, "Date")
    try:
        return parsedate_to_datetime(raw) if raw else None
    except (TypeError, ValueError):
        return None


def parse_fetch(data: list) -> list[tuple[bytes, bytes]]:
    """imaplib's fetch response as (metadata, literal) pairs. Items the
    server sent after the literal (`FLAGS (...))`) come as the next element,
    and join the metadata."""
    out = []
    for i, item in enumerate(data):
        if isinstance(item, tuple) and len(item) == 2:
            after = data[i + 1] if i + 1 < len(data) and isinstance(data[i + 1], bytes) else b""
            out.append((item[0] + b" " + after, item[1]))
    return out


def _summary(meta: bytes, raw: bytes, cls: type[Summary] = Summary, **extra) -> tuple[EmailMessage, Summary]:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    assert isinstance(msg, EmailMessage)
    ids = {k: (m.group(1).decode() if (m := p.search(meta)) else "") for k, p in _META.items()}
    flags = (f.group(1).decode() if (f := _FLAGS.search(meta)) else "").split()
    return msg, cls(id=ids["msgid"], thread=ids["thrid"], date=_date(msg), sender=_header(msg, "From"),
                    to=_header(msg, "To"), subject=_header(msg, "Subject"), labels=_labels(meta),
                    unread="\\Seen" not in flags, **extra)


@dataclass
class Gmail:
    address: str
    password: str = field(repr=False)
    host: str = HOST

    @property
    def configured(self) -> bool:
        return bool(self.address and self.password)

    def _open(self, write: bool = False) -> ReadOnlyIMAP:
        conn = (MailboxIMAP if write else ReadOnlyIMAP)(self.host, timeout=TIMEOUT)
        try:
            conn.login(self.address, self.password)
            typ, lines = conn.list()
            folder = all_mail(lines or []) if typ == "OK" else None
            if folder is None:
                raise LookupError("no All Mail folder; is it shown in IMAP? (Gmail settings, Labels)")
            if write:
                conn.move_to = trash(lines or [])
            typ, _ = conn.select(folder, readonly=not write)  # EXAMINE when only reading
            if typ != "OK":
                raise LookupError("All Mail would not open")
        except BaseException:
            _close(conn)
            raise
        return conn

    def _uids(self, conn: ReadOnlyIMAP, *criteria: str) -> list[bytes]:
        typ, data = conn.uid("SEARCH", *criteria)
        if typ != "OK" or not data or not data[0]:
            return []
        return data[0].split()

    def _fetch(self, conn: ReadOnlyIMAP, uids: list[bytes], what: str) -> list[tuple[bytes, bytes]]:
        if not uids:
            return []
        typ, data = conn.uid("FETCH", b",".join(uids).decode(), f"(X-GM-MSGID X-GM-THRID X-GM-LABELS FLAGS {what})")
        return parse_fetch(data) if typ == "OK" else []

    def search(self, query: str, limit: int = 10) -> list[Summary]:
        """The newest `limit` messages matching a Gmail search, newest first."""
        conn = self._open()
        try:
            # CHARSET UTF-8 with the query as a literal, so a name with an accent searches.
            conn.literal = query.encode("utf-8")  # pyright: ignore[reportAttributeAccessIssue]
            uids = self._uids(conn, "CHARSET", "UTF-8", "X-GM-RAW")
            uids = sorted(uids, key=int)[-limit:]
            heads = "BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT DATE)]"
            out = [_summary(meta, raw)[1] for meta, raw in self._fetch(conn, uids, heads)]
        finally:
            _close(conn)
        return sorted(out, key=lambda s: s.date.timestamp() if s.date else 0, reverse=True)

    def _messages(self, conn: ReadOnlyIMAP, uids: list[bytes]) -> list[Message]:
        out = []
        for meta, raw in self._fetch(conn, uids, "BODY.PEEK[]"):
            msg, m = _summary(meta, raw, Message)
            assert isinstance(m, Message)
            m.cc = _header(msg, "Cc")
            m.body, m.attachments = body_text(msg)
            out.append(m)
        return sorted(out, key=lambda s: s.date.timestamp() if s.date else 0)

    def read(self, message_id: str) -> Message | None:
        """One message by its id, with its text."""
        if not message_id.isdigit():
            return None
        conn = self._open()
        try:
            found = self._messages(conn, self._uids(conn, "X-GM-MSGID", message_id)[:1])
        finally:
            _close(conn)
        return found[0] if found else None

    def thread(self, message_id: str, limit: int = 20) -> list[Message]:
        """Every message in the thread `message_id` belongs to, oldest first
        (the newest `limit` of a longer one)."""
        if not message_id.isdigit():
            return []
        conn = self._open()
        try:
            uids = self._uids(conn, "X-GM-MSGID", message_id)[:1]
            meta = self._fetch(conn, uids, "BODY.PEEK[HEADER.FIELDS (DATE)]")
            m = _META["thrid"].search(meta[0][0]) if meta else None
            if not m:
                return []
            uids = sorted(self._uids(conn, "X-GM-THRID", m.group(1).decode()), key=int)[-limit:]
            return self._messages(conn, uids)
        finally:
            _close(conn)


    # Filing. Each takes message ids (X-GM-MSGID) and returns the ones it
    # found and changed; an id that matches nothing is left out.

    def _find(self, conn: ReadOnlyIMAP, ids: list[str]) -> dict[str, bytes]:
        found = {}
        for i in ids:
            if i.isdigit() and (uids := self._uids(conn, "X-GM-MSGID", i)):
                found[i] = uids[0]
        return found

    def summaries(self, ids: list[str]) -> list[Summary]:
        """Who sent each message and what it is about, for a card that asks
        before anything changes."""
        conn = self._open()
        try:
            found = self._find(conn, ids)
            heads = "BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT DATE)]"
            out = [_summary(meta, raw)[1] for meta, raw in self._fetch(conn, list(found.values()), heads)]
        finally:
            _close(conn)
        return sorted(out, key=lambda s: s.date.timestamp() if s.date else 0, reverse=True)

    def change(self, ids: list[str], *, add_labels: Sequence[str] = (), remove_labels: Sequence[str] = (),
               add_flags: Sequence[str] = (), remove_flags: Sequence[str] = ()) -> list[str]:
        """Add and remove labels (`label_arg` names) and flags (\\Seen, \\Flagged)."""
        stores = [("+X-GM-LABELS", [label_arg(n) for n in add_labels]),
                  ("-X-GM-LABELS", [label_arg(n) for n in remove_labels]),
                  ("+FLAGS", list(add_flags)), ("-FLAGS", list(remove_flags))]
        conn = self._open(write=True)
        try:
            found = self._find(conn, ids)
            if found:
                uidset = b",".join(found.values()).decode()
                for item, values in stores:
                    if values:
                        typ, _ = conn.uid("STORE", uidset, item, "(" + " ".join(values) + ")")
                        if typ != "OK":
                            raise LookupError("Gmail refused the change")
        finally:
            _close(conn)
        return list(found)

    def trash(self, ids: list[str]) -> list[str]:
        """Move messages to Trash, where Gmail keeps them 30 days."""
        conn = self._open(write=True)
        try:
            if conn.move_to is None:
                raise LookupError("no Trash folder in IMAP")
            found = self._find(conn, ids)
            if found:
                typ, _ = conn.uid("MOVE", b",".join(found.values()).decode(), conn.move_to)
                if typ != "OK":
                    raise LookupError("Gmail refused the move")
        finally:
            _close(conn)
        return list(found)


def _close(conn: imaplib.IMAP4) -> None:
    try:
        conn.logout()
    except Exception as e:  # the answer is already in hand; a failed goodbye costs nothing
        logger.debug("gmail logout failed: %s", type(e).__name__)
