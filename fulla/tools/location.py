"""Where the owner is, from their phone (see fulla/location.py). The manager's
alone: no friend's or group's agent holds these, by `social_tools` and
`GROUP_TOOL_SETS` not naming them."""

# Module state is set by init() before any tool runs; it is None only before then.
# pyright: reportOptionalMemberAccess=false

from __future__ import annotations

from datetime import datetime

from fulla.location import DEFAULT_RADIUS_M, Fix, LocationStore
from fulla.tooldef import tool
from fulla.tools import clock

_store: LocationStore | None = None

# Past this, the fix is said to be old: the phone may be off, or OwnTracks
# stopped sending. Significant-change mode is quiet while the owner is still,
# so a few hours at home is normal; the note says what old can mean.
STALE_AFTER_S = 6 * 3600

SOURCES = {"owntracks": "their phone (OwnTracks)", "telegram": "a location they shared in Telegram"}


def init(*, store: LocationStore | None):
    global _store
    _store = store


def _ago(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 1:
        return "just now"
    if minutes < 90:
        return f"{minutes} min ago"
    hours = minutes / 60
    if hours < 36:
        return f"{hours:.0f} h ago"
    return f"{hours / 24:.0f} days ago"


def _local(iso: str) -> datetime:
    return datetime.fromisoformat(iso).astimezone(clock.local_now().tzinfo)


def _where(fix: Fix) -> str:
    """The named place the fix is at, or near, in words."""
    if fix.regions:
        return "inside " + ", ".join(fix.regions)
    near = _store.nearest(fix)
    if near is None:
        return "at no place they have named"
    place, metres = near
    if metres <= place.radius_m + min(fix.accuracy_m or 0, 100):
        return f"at {place.name}"
    if metres < 1000:
        return f"about {metres:.0f} m from {place.name}"
    return f"about {metres / 1000:.1f} km from {place.name}"


def describe(now: datetime | None = None) -> str:
    """The answer `where_is_owner` gives."""
    now = now or clock.local_now()
    fix = _store.latest
    if fix is None:
        return ("No location yet: nothing has come from the owner's phone. OwnTracks may not be set up "
                "on it; they can also share a location in Telegram.")
    taken = _local(fix.at)
    age = (now - taken).total_seconds()
    acc = f", within {fix.accuracy_m:.0f} m" if fix.accuracy_m else ""
    lines = [(f"Last known: {_where(fix)} ({fix.lat:.5f}, {fix.lon:.5f}{acc}), "
             f"{_ago(age)} at {taken:%a %H:%M}, from {SOURCES.get(fix.source, fix.source)}.")]
    if age > STALE_AFTER_S:
        lines.append("That is old: the phone may be off or out of signal, or OwnTracks stopped sending. "
                     "It reports when they move, so a quiet phone can also mean they have stayed put.")
    if fix.battery is not None and fix.battery <= 15:
        lines.append(f"The phone's battery was at {fix.battery}%.")
    recent = _store.transitions[-5:]
    if recent:
        lines.append("Recent: " + "; ".join(
            f"{'arrived at' if t.event == 'enter' else 'left'} {t.place} {_local(t.at):%a %H:%M}" for t in recent))
    if _store.places:
        lines.append("Named places: " + ", ".join(p.name for p in _store.places) + ".")
    return "\n".join(lines)


@tool
def where_is_owner() -> str:
    """Where the owner is, as their phone last reported it: the named place they are at or
    near, coordinates, how old the fix is, and their last few arrivals and departures. Call
    it when where they are matters to the answer: nearby places, travel, weather, how long
    to get somewhere, "am I home", or a reminder that depends on place. Say how old it is
    when it is not fresh. Never pass their location to anyone else, and never put it into
    a web search with their name."""
    return describe()


@tool(side_effect=True)
def save_place(name: str, radius_m: float = DEFAULT_RADIUS_M) -> str:
    """Name the place the owner is at now, from their phone's latest fix ("this is the
    gym", "remember this spot as home"). `radius_m` is how far around it still counts as
    being there. Only on the owner's word, while they are there."""
    try:
        place = _store.save_place(name, radius_m)
    except ValueError as e:
        return str(e)
    fix = _store.latest
    age = (clock.local_now() - _local(fix.at)).total_seconds() if fix else 0
    warn = f" Note: the fix it is based on is {_ago(age)}." if age > 1800 else ""
    return f"Saved {place.name} ({place.lat:.5f}, {place.lon:.5f}, {place.radius_m:.0f} m).{warn}"


@tool(side_effect=True)
def drop_place(name: str) -> str:
    """Forget a place the owner named."""
    return f"Dropped {name}." if _store.drop_place(name) else f"No place named {name}."


@tool(side_effect=True)
def forget_location() -> str:
    """Delete what the phone has reported: the last fix and the arrivals and departures.
    Named places stay. Only on the owner's word. It does not stop the phone sending;
    that is turned off in the OwnTracks app."""
    _store.forget()
    return "Deleted the last location and the arrivals and departures. Named places are kept."
