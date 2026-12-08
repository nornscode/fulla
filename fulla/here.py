"""The owner's time zone right now.

`config.fulla.timezone` is home. While the owner travels, the zone their
phone last reported (`LocationStore.zone`, set by `follow.ZoneFollower`)
takes its place: `now`, reminders, follow-ups, the timers and the prompt's
"times are ..." all read `zone()`, so 9am means 9am where the owner is.
Nothing here converts a time; it only names the zone.
"""

from __future__ import annotations

from collections.abc import Callable

_home = "UTC"
_current: Callable[[], str | None] = lambda: None


def init(*, home: str, current: Callable[[], str | None] | None = None) -> None:
    global _home, _current
    _home = home
    _current = current or (lambda: None)


def home() -> str:
    return _home


def zone(default: str | None = None) -> str:
    """Where the owner is, else `default`, else home."""
    return _current() or default or _home


def away() -> bool:
    """Whether the owner is in a zone other than home."""
    return zone() != _home
