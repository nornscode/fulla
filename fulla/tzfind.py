"""The time zone at a point, from the zone table that ships with tzdata.

`zone1970.tab` gives each IANA zone the coordinates of its principal city.
The zone at a point is taken to be the zone of the nearest such city: no
polygons, no new dependency, and right wherever the owner is likely to be
(a city, an airport) except close to a zone border far from either
principal city. `follow.ZoneFollower` guards against that with
`same_clock`: a guess that keeps the clock as it was changes nothing.
"""

from __future__ import annotations

import functools
import importlib.resources
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fulla.location import distance_m

_SYSTEM = Path("/usr/share/zoneinfo/zone1970.tab")
_COORD = re.compile(r"^([+-]\d{4,6})([+-]\d{5,7})$")


def _degrees(text: str, deg_digits: int) -> float:
    sign = -1 if text[0] == "-" else 1
    digits = text[1:]
    d, rest = int(digits[:deg_digits]), digits[deg_digits:]
    m = int(rest[:2])
    s = int(rest[2:4]) if len(rest) >= 4 else 0
    return sign * (d + m / 60 + s / 3600)


def parse_table(text: str) -> list[tuple[float, float, str]]:
    """(lat, lon, zone) for each row of a zone1970.tab."""
    out = []
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) < 3:
            continue
        m = _COORD.match(fields[1])
        if not m:
            continue
        out.append((_degrees(m.group(1), 2), _degrees(m.group(2), 3), fields[2]))
    return out


@functools.cache
def _table() -> tuple[tuple[float, float, str], ...]:
    try:
        text = importlib.resources.files("tzdata.zoneinfo").joinpath("zone1970.tab").read_text()
    except (ModuleNotFoundError, FileNotFoundError, OSError):
        text = _SYSTEM.read_text() if _SYSTEM.exists() else ""
    return tuple(parse_table(text))


def zone_at(lat: float, lon: float) -> str | None:
    """The IANA zone of the principal city nearest (lat, lon), or None
    without a zone table."""
    table = _table()
    if not table:
        return None
    return min(table, key=lambda row: distance_m(lat, lon, row[0], row[1]))[2]


def same_clock(a: str, b: str, year: int | None = None) -> bool:
    """Whether two zones keep the same clock all year (America/Toronto and
    America/Detroit do): equal offsets in midwinter and midsummer."""
    if a == b:
        return True
    y = year or datetime.now().year
    try:
        za, zb = ZoneInfo(a), ZoneInfo(b)
    except (KeyError, ValueError, OSError):
        return False
    for month in (1, 7):
        moment = datetime(y, month, 15, 12)
        if moment.replace(tzinfo=za).utcoffset() != moment.replace(tzinfo=zb).utcoffset():
            return False
    return True
