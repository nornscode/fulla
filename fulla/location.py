"""Where the owner is: what their phone last said, and the places they named.

The phone is not a Norns worker. A worker holds a WebSocket open, and a phone
drops it the moment the app is in the background; Norns could not wake it
either, since nothing can reach a phone. So the phone pushes instead: the
OwnTracks app, in HTTP mode, POSTs each fix and each region crossing to
`/location` on the Fly app (`server.py`), and a location the owner shares in
Telegram is recorded the same way (`channel.py`). The manager reads it with
`where_is_owner` (`tools/location.py`); nobody else can.

Kept small on purpose, in `location.json`: the latest fix only, the last few
region crossings, the places the owner named, and the time zone the owner
is in (`zone`, kept by `follow.ZoneFollower`; `here.zone` reads it). No track history: "where
was I on Tuesday" is not something Fulla needs to be able to answer, and
what is not kept cannot leak. `forget` wipes the fix and the crossings.
"""

from __future__ import annotations

import json
import logging
import math
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

log = logging.getLogger(__name__)

# Region crossings kept, newest last. Enough to say "left home at 8:12,
# got to the office at 8:41"; not a diary.
MAX_TRANSITIONS = 20
# A place the owner names around their current fix, unless they say how big.
DEFAULT_RADIUS_M = 150


@dataclass
class Fix:
    lat: float
    lon: float
    at: str  # ISO 8601, UTC: when the phone took it, not when it arrived
    source: str  # "owntracks" | "telegram"
    accuracy_m: float | None = None
    regions: list[str] = field(default_factory=list)  # OwnTracks regions the phone says it is inside
    battery: int | None = None


@dataclass
class Transition:
    event: str  # "enter" | "leave"
    place: str
    at: str  # ISO 8601, UTC
    source: str = "owntracks"


@dataclass
class Place:
    name: str
    lat: float
    lon: float
    radius_m: float = DEFAULT_RADIUS_M


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in metres (haversine)."""
    r = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _when(epoch) -> str:
    return datetime.fromtimestamp(float(epoch), UTC).isoformat(timespec="seconds")


def _coord(value, limit: float) -> float:
    x = float(value)
    if not math.isfinite(x) or abs(x) > limit:
        raise ValueError(f"coordinate out of range: {value!r}")
    return x


def parse_owntracks(payload: dict) -> Fix | Transition | None:
    """One OwnTracks HTTP payload as a Fix or a Transition, or None for a
    kind we do not use (waypoints, status, card, lwt...). ValueError for a
    location or transition that is malformed. The format is OwnTracks's
    JSON (owntracks.org/booklet/tech/json): `tst` is epoch seconds, `acc`
    metres, `inregions` the regions the phone is inside."""
    kind = payload.get("_type")
    try:
        if kind == "location":
            regions = payload.get("inregions") or []
            batt = payload.get("batt")
            acc = payload.get("acc")
            return Fix(
                lat=_coord(payload["lat"], 90), lon=_coord(payload["lon"], 180),
                at=_when(payload["tst"]), source="owntracks",
                accuracy_m=float(acc) if isinstance(acc, (int, float)) else None,
                regions=[str(r) for r in regions if str(r).strip()] if isinstance(regions, list) else [],
                battery=int(batt) if isinstance(batt, (int, float)) else None,
            )
        if kind == "transition":
            event = payload.get("event")
            place = str(payload.get("desc") or "").strip()
            if event not in ("enter", "leave") or not place:
                raise ValueError("a transition needs event enter|leave and a desc")
            return Transition(event=event, place=place, at=_when(payload["tst"]))
    except (KeyError, TypeError) as e:
        raise ValueError(f"bad {kind} payload: {e}") from None
    return None


class LocationStore:
    """`location.json`: {"latest": Fix|null, "transitions": [...], "places": [...]}.
    Written by the server's threads and the tools, so every change is under
    one lock and saved through a temporary file."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self.latest: Fix | None = None
        self.transitions: list[Transition] = []
        self.places: list[Place] = []
        self.zone: str | None = None  # IANA; None until the phone has said where it is
        # Called, outside the lock, with each item `record` keeps.
        self.listeners: list[Callable[[Fix | Transition], None]] = []
        if path.exists():
            raw = json.loads(path.read_text() or "{}")
            if raw.get("latest"):
                self.latest = Fix(**raw["latest"])
            self.transitions = [Transition(**t) for t in raw.get("transitions", [])]
            self.places = [Place(**p) for p in raw.get("places", [])]
            self.zone = raw.get("zone") or None

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({
            "latest": asdict(self.latest) if self.latest else None,
            "transitions": [asdict(t) for t in self.transitions],
            "places": [asdict(p) for p in self.places],
            "zone": self.zone,
        }, indent=2))
        tmp.replace(self.path)

    def record(self, item: Fix | Transition) -> bool:
        """Keep a fix if it is newer than the one held (OwnTracks sends a
        queue of old ones after being offline, oldest first, and a late one
        must not replace a fresh one); keep a crossing once. True if kept.
        Each listener hears what was kept; one that fails is logged, never
        the phone's problem."""
        with self._lock:
            if isinstance(item, Fix):
                if self.latest is not None and item.at < self.latest.at:
                    return False
                self.latest = item
            else:
                if item in self.transitions:
                    return False
                self.transitions.append(item)
                self.transitions.sort(key=lambda t: t.at)
                del self.transitions[:-MAX_TRANSITIONS]
            self._save()
        for listener in list(self.listeners):
            try:
                listener(item)
            except Exception:
                log.exception("a location listener failed")
        return True

    def set_zone(self, zone: str | None) -> None:
        with self._lock:
            self.zone = zone
            self._save()

    def save_place(self, name: str, radius_m: float = DEFAULT_RADIUS_M) -> Place:
        """Name the spot of the latest fix. Replaces a place of the same name.
        ValueError with no fix to name."""
        name = name.strip()
        if not name:
            raise ValueError("A place needs a name.")
        with self._lock:
            if self.latest is None:
                raise ValueError("No location from the phone yet, so there is nothing to name.")
            place = Place(name=name, lat=self.latest.lat, lon=self.latest.lon,
                          radius_m=max(25.0, float(radius_m)))
            self.places = [p for p in self.places if p.name.lower() != name.lower()] + [place]
            self._save()
            return place

    def drop_place(self, name: str) -> bool:
        with self._lock:
            before = len(self.places)
            self.places = [p for p in self.places if p.name.lower() != name.strip().lower()]
            if len(self.places) == before:
                return False
            self._save()
            return True

    def forget(self) -> None:
        """Wipe the fix and the crossings. Named places stay: they are the
        owner's words, not the phone's. So does the zone: it is the clock
        the owner's timers keep, and dropping it would move them all."""
        with self._lock:
            self.latest = None
            self.transitions = []
            self._save()

    def nearest(self, fix: Fix) -> tuple[Place, float] | None:
        """The closest named place and its distance in metres, or None."""
        if not self.places:
            return None
        return min(((p, distance_m(fix.lat, fix.lon, p.lat, p.lon)) for p in self.places),
                   key=lambda x: x[1])
