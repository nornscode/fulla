"""Fulla's schedule: its triggers in Norns, Fulla's to make and move.

A trigger is Norns's timer: a cron, a message, an agent and a conversation
key. Fulla's used to be made by hand with `nornsctl` and re-made by hand when
the messenger changed. Now the owner says when ("brief at 7", "check in every
two hours on weekdays", "every Friday at 4 ask me about the week") and the
manager's tools (`tools/schedule.py`) create, change and remove them with
the Norns key it already holds. Nothing else does: no sync at start, nothing
in CI. Triggers are Norns data, and `nornsctl triggers list` is always the
truth.

What is fixed in code, not an argument: a trigger of Fulla's starts the manager
in the standing conversation (`config.conversation_key`), since that is the
one conversation the channel relays. Times are the owner's: the tool takes
local times and days and this module builds a cron in those local terms,
which Norns reads in the trigger's own `timezone`, so the model never
converts a zone and a clock change moves nothing. A timer set in the zone
the owner is in follows them (`follow.ZoneFollower` moves it when their
phone crosses into another zone); one set with a zone named ("4pm Pacific")
stays in that zone. Older timers are UTC crons (`timezone` Etc/UTC, or a
Norns without zones): those are shown in local time with a note, and setting
one again makes it local.

A timer can also be an event trigger (`kind` "event"): it starts the manager
when the owner's phone crosses into a new zone or arrives at or leaves a
place they named (`EVENTS`), rather than at a time.

`TURNS` are the scheduled messages the manager's prompt knows what to do
with (the brief, the check-in, the nightly review, the shipping check, the
personal question);
any other message is one the owner wrote for the timer to say.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

# The scheduled turns the prompt describes, by trigger name: the message each
# must carry for the manager to recognise it, and the default time in docs/using.md.
TURNS = {
    "morning-brief": ("[scheduled] morning brief", "every day at 08:00"),
    "check-in": ("[scheduled] check-in", "every day at 09:00, 11:00, 13:00, 15:00, 17:00, 19:00"),
    "nightly-review": ("[scheduled] nightly review", "every day at 00:00"),
    "shipping-check": ("[scheduled] shipping check", "every day at 00:30"),
    "question": ("[scheduled] question", "tue, fri at 19:30"),
}

# What the manager's prompt looks for to know a message came from a timer and
# not from the owner: it then never asks a question (which would park the
# standing conversation and swallow the owner's next message as the answer),
# and writes to the owner or stays silent. Every timer's message carries it,
# the owner's own included.
MARKER = "[scheduled]"


def marked(message: str) -> str:
    """`message` as a timer must say it: behind the marker, once."""
    text = message.strip()
    if text.lower().startswith(MARKER):
        return MARKER + text[len(MARKER):]
    return f"{MARKER} {text}"


DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_DAY_NUMBER = {name: (i + 1) % 7 for i, name in enumerate(DAY_NAMES)}  # cron: 0 is Sunday
DAY_WORDS = {"": "*", "daily": "*", "every day": "*", "everyday": "*", "all": "*", "*": "*",
             "weekdays": "1-5", "weekday": "1-5", "weekends": "0,6", "weekend": "0,6"}


class BadSpec(ValueError):
    """A time or day that cannot become a schedule; `str(e)` says why, for the owner."""


_TIME_RE = re.compile(r"^\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?\s*$", re.IGNORECASE)


def parse_time(text: str) -> str:
    """"7", "7am", "07:30", "7:30 pm", "noon", "midnight" to HH:MM, or BadSpec."""
    low = text.strip().lower()
    if low in ("noon", "midday"):
        return "12:00"
    if low == "midnight":
        return "00:00"
    m = _TIME_RE.match(low)
    if not m:
        raise BadSpec(f"I don't understand the time {text.strip()!r}.")
    hour, minute = int(m.group(1)), int(m.group(2) or 0)
    suffix = (m.group(3) or "").replace(".", "")
    if suffix == "pm" and hour < 12:
        hour += 12
    if suffix == "am" and hour == 12:
        hour = 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise BadSpec(f"{text.strip()!r} is not a time of day.")
    return f"{hour:02d}:{minute:02d}"


def parse_times(text: str) -> tuple[str, ...]:
    """A list of local times, "7:30" or "9, 11 and 1pm", sorted; one minute for all."""
    parts = [p for p in re.split(r"\s*(?:,|;|\band\b|\n)\s*", text.strip()) if p]
    if not parts:
        raise BadSpec("Say at least one time.")
    times = sorted({parse_time(p) for p in parts})
    if len({t[3:] for t in times}) > 1:
        raise BadSpec("The times have to share a minute (7:00 and 9:00, not 7:30 and 9:00).")
    return tuple(times)


def parse_days(text: str) -> str:
    """"", "daily", "weekdays", "weekends" or day names ("mon, wed, fri") to a cron
    day-of-week field, or BadSpec."""
    low = text.strip().lower()
    if low in DAY_WORDS:
        return DAY_WORDS[low]
    numbers = set()
    for part in re.split(r"\s*(?:,|;|\band\b)\s*", low):
        key = part.strip()[:3]
        if key not in _DAY_NUMBER:
            raise BadSpec(f"I don't understand the days {text.strip()!r}.")
        numbers.add(_DAY_NUMBER[key])
    return "*" if len(numbers) == 7 else ",".join(str(n) for n in sorted(numbers))


def _field(text: str, top: int) -> list[int]:
    """The values a cron field names: lists, ranges, steps, `*`."""
    out = []
    for part in text.split(","):
        step = 1
        if "/" in part:
            part, step_text = part.split("/", 1)
            step = int(step_text)
        if part == "*":
            lo, hi = 0, top
        elif "-" in part:
            lo, hi = (int(x) for x in part.split("-", 1))
        else:
            lo = hi = int(part)
        out.extend(range(lo, hi + 1, step))
    return sorted(set(out))


def _today(tz: str, now: datetime | None) -> datetime:
    zone = ZoneInfo(tz)
    return (now or datetime.now(zone)).astimezone(zone)


def cron_for(times: tuple[str, ...], days: str, tz: str, now: datetime | None = None) -> str:
    """A UTC cron for local `times` on `days` (a cron day-of-week field), with
    the zone's offset at `now`. A time that falls on the previous or next UTC
    day takes restricted days with it; times that would move them differently
    are refused."""
    today = _today(tz, now).date()
    zone = ZoneInfo(tz)
    minute = int(times[0][3:])
    hours, shifts = set(), set()
    for t in times:
        local = datetime(today.year, today.month, today.day, int(t[:2]), int(t[3:]), tzinfo=zone)
        utc = local.astimezone(ZoneInfo("UTC"))
        hours.add(utc.hour)
        shifts.add((utc.date() - today).days)
    hour_field = ",".join(str(h) for h in sorted(hours))
    if days == "*":
        return f"{minute} {hour_field} * * *"
    if len(shifts) > 1:
        raise BadSpec("Those times straddle midnight UTC on chosen days; pick times closer "
                      "together, or every day.")
    shift = shifts.pop()
    moved = sorted((d + shift) % 7 for d in _field(days, 6))
    return f"{minute} {hour_field} * * {','.join(map(str, moved))}"


def describe_days(days: str) -> str:
    if days == "*":
        return "every day"
    numbers = _field(days, 6)
    if numbers == [1, 2, 3, 4, 5]:
        return "weekdays"
    if numbers == [0, 6]:
        return "weekends"
    return ", ".join(DAY_NAMES[(n - 1) % 7].capitalize() for n in numbers)


def describe_cron(cron: str, tz: str, now: datetime | None = None) -> str:
    """A UTC cron in the owner's own terms ("weekdays at 09:00, 11:00"), or the
    cron itself marked UTC when it says something this module cannot (an
    alias, a day of the month, several minutes)."""
    fields = cron.split()
    try:
        if len(fields) != 5 or fields[2] != "*" or fields[3] != "*":
            raise BadSpec(cron)
        minutes = _field(fields[0], 59)
        if len(minutes) != 1:
            raise BadSpec(cron)
        today = _today(tz, now).date()
        zone = ZoneInfo(tz)
        times, shifts = [], set()
        for hour in _field(fields[1], 23):
            utc = datetime(today.year, today.month, today.day, hour, minutes[0], tzinfo=ZoneInfo("UTC"))
            local = utc.astimezone(zone)
            times.append(f"{local.hour:02d}:{local.minute:02d}")
            shifts.add((local.date() - today).days)
        when = ", ".join(sorted(times))
        if fields[4] == "*":
            return f"every day at {when}"
        if len(shifts) > 1:
            raise BadSpec(cron)
        shift = shifts.pop()
        days = ",".join(str(d) for d in sorted((n + shift) % 7 for n in _field(fields[4], 6)))
        return f"{describe_days(days)} at {when}"
    except (BadSpec, ValueError):
        return f"cron {cron} (UTC)"


UTC_ZONES = ("Etc/UTC", "UTC", "Etc/GMT", "GMT")

# The events Fulla posts to Norns (`follow.py`), by what the owner says. A
# place event is narrowed to one place by the trigger's filter.
EVENTS = {
    "zone": "owner.zone_changed",
    "arrive": "owner.arrived",
    "leave": "owner.left",
}


def local_cron(times: tuple[str, ...], days: str) -> str:
    """A cron in local terms, for a trigger Norns reads in its own zone."""
    minute = int(times[0][3:])
    hours = ",".join(str(h) for h in sorted({int(t[:2]) for t in times}))
    return f"{minute} {hours} * * {days}"


def describe_local(cron: str) -> str:
    """A local cron in the owner's terms, or the cron itself when it says
    something this module cannot."""
    fields = cron.split()
    try:
        if len(fields) != 5 or fields[2] != "*" or fields[3] != "*":
            raise BadSpec(cron)
        minutes = _field(fields[0], 59)
        if len(minutes) != 1:
            raise BadSpec(cron)
        when = ", ".join(f"{h:02d}:{minutes[0]:02d}" for h in _field(fields[1], 23))
        return f"{describe_days(fields[4])} at {when}"
    except (BadSpec, ValueError):
        return f"cron {cron}"


def parse_on(text: str) -> tuple[str, dict]:
    """What an event timer listens for, in the owner's words, to (event,
    filter): "zone change", "arrive gym", "leave home". BadSpec otherwise."""
    words = text.strip().lower().split(None, 1)
    if not words:
        raise BadSpec("Say what the timer listens for.")
    head, rest = words[0], (words[1].strip() if len(words) > 1 else "")
    if head in ("zone", "timezone", "time-zone") or text.strip().lower() in ("zone change", "new zone", "time zone change"):
        return EVENTS["zone"], {}
    if head in ("arrive", "arrive-at", "enter", "reach") and rest:
        return EVENTS["arrive"], {"place": rest.removeprefix("at ").strip()}
    if head in ("leave", "left", "exit") and rest:
        return EVENTS["leave"], {"place": rest.strip()}
    raise BadSpec(f"I can listen for \"zone change\", \"arrive <place>\" or \"leave <place>\", not {text.strip()!r}.")


def utc_to_local(cron: str, tz: str, now: datetime | None = None) -> str | None:
    """A UTC cron as the local cron that fires at the same moments in `tz`
    today, or None when it says something this module cannot read."""
    fields = cron.split()
    try:
        if len(fields) != 5 or fields[2] != "*" or fields[3] != "*":
            return None
        minutes = _field(fields[0], 59)
        if len(minutes) != 1:
            return None
        today = _today(tz, now).date()
        zone = ZoneInfo(tz)
        hours, shifts = set(), set()
        for hour in _field(fields[1], 23):
            utc = datetime(today.year, today.month, today.day, hour, minutes[0], tzinfo=ZoneInfo("UTC"))
            local = utc.astimezone(zone)
            hours.add(local.hour)
            shifts.add((local.date() - today).days)
        minute = utc.astimezone(zone).minute
        hour_field = ",".join(str(h) for h in sorted(hours))
        if fields[4] == "*":
            return f"{minute} {hour_field} * * *"
        if len(shifts) > 1:
            return None
        shift = shifts.pop()
        if shift == 0:
            return f"{minute} {hour_field} * * {fields[4]}"
        return f"{minute} {hour_field} * * {','.join(str(d) for d in sorted((n + shift) % 7 for n in _field(fields[4], 6)))}"
    except ValueError:
        return None


@dataclass
class Trigger:
    """A trigger as Norns renders it; `norns_api.NornsApi.list_triggers` builds these."""
    id: int
    agent_id: int
    name: str
    cron: str | None
    message: str
    conversation_key: str | None
    enabled: bool
    last_fired_at: str | None = None
    kind: str = "schedule"
    timezone: str = "Etc/UTC"
    event: str | None = None
    event_filter: dict = field(default_factory=dict)

    @property
    def local(self) -> bool:
        """Whether Norns reads its cron in a real zone (not a UTC cron)."""
        return self.kind == "schedule" and self.timezone not in UTC_ZONES


def describe(t: Trigger, tz: str, now: datetime | None = None, zones: bool = False) -> str:
    """When a trigger runs, for the owner, who is in `tz`. `zones` says Norns
    reads crons in a zone, so a UTC timer is one that could be local."""
    if t.kind == "event":
        what = {EVENTS["zone"]: "when you move to another time zone",
                EVENTS["arrive"]: "when you arrive at {place}",
                EVENTS["leave"]: "when you leave {place}"}.get(t.event or "", f"on the event {t.event}")
        return what.format(place=t.event_filter.get("place", "a place"))
    if t.local:
        when = describe_local(t.cron or "")
        return when if t.timezone == tz else f"{when} {t.timezone} time (stays there when you travel)"
    note = " [a UTC timer: does not follow you or clock changes; set it again to fix]" if zones else ""
    return describe_cron(t.cron or "", tz, now) + note


def render(triggers: list[Trigger], tz: str, conversation_key: str, now: datetime | None = None,
           zones: bool = False) -> str:
    if not triggers:
        return "No triggers."
    lines = []
    for t in sorted(triggers, key=lambda t: t.name):
        state = "" if t.enabled else " [off]"
        where = "" if t.conversation_key == conversation_key else " [not in your conversation; set it again to move it]"
        turn = " (a scheduled turn of yours)" if any(t.message == m for m, _ in TURNS.values()) else ""
        lines.append(f"{t.name}{state}: {describe(t, tz, now, zones)}{where}")
        lines.append(f"    says: {t.message}{turn}")
        if t.last_fired_at:
            lines.append(f"    last ran {t.last_fired_at[:16].replace('T', ' ')} UTC")
    return "\n".join(lines)


def valid_name(name: str) -> bool:
    return bool(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", name))


class Pins:
    """`timer_pins.json`: the names of the timers the owner tied to one zone
    ("4pm Pacific"). Norns keeps a zone per trigger but not why, and a timer
    pinned to the zone the owner happens to be in looks the same as one
    that follows them; this is the difference. `follow.ZoneFollower` moves
    every local timer not listed here."""

    def __init__(self, path: Path | None = None):
        self.path = path
        self._names: set[str] = set()
        if path is not None and path.exists():
            self._names = set(json.loads(path.read_text() or "[]"))

    def __contains__(self, name: object) -> bool:
        return name in self._names

    def set(self, name: str, pinned: bool) -> None:
        if (name in self._names) == pinned:
            return
        (self._names.add if pinned else self._names.discard)(name)
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(sorted(self._names)))
            tmp.replace(self.path)
