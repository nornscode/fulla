"""Cal.com, for the public Fulla's meetings: free slots, a pending booking, and the owner's decision.

The event type is the owner's, set to require confirmation, so a booking a
visitor asks for is `pending` until the owner decides. Cal.com sends the
invites and the emails; Fulla never writes to a calendar itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx

API = "https://api.cal.com/v2"
SLOTS_VERSION = "2024-09-04"
BOOKINGS_VERSION = "2026-02-25"


class CalcomError(Exception):
    pass


@dataclass(frozen=True)
class Booking:
    uid: str
    status: str  # pending | accepted | rejected | cancelled | awaiting_host
    start: str


class Calcom:
    def __init__(self, api_key: str, event_type_id: int, client: httpx.Client | None = None):
        self.event_type_id = event_type_id
        self.http = client or httpx.Client(base_url=API, timeout=20,
                                           headers={"authorization": f"Bearer {api_key}"})

    def _call(self, method: str, path: str, version: str, **kwargs) -> dict:
        try:
            r = self.http.request(method, path, headers={"cal-api-version": version}, **kwargs)
        except httpx.HTTPError as e:
            raise CalcomError(f"Cal.com unreachable: {e}") from e
        if r.status_code >= 400:
            raise CalcomError(f"Cal.com said {r.status_code}: {r.text[:200]}")
        body = r.json()
        if body.get("status") != "success":
            raise CalcomError(f"Cal.com said {body.get('error') or body}")
        return body.get("data") or {}

    def slots(self, days: int, tz: str, now: datetime | None = None) -> dict[str, list[str]]:
        """Free start times over the next `days`, by local date, in `tz`."""
        now = now or datetime.now(UTC)
        data = self._call("GET", "/slots", SLOTS_VERSION, params={
            "eventTypeId": self.event_type_id, "timeZone": tz,
            "start": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "end": (now + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        })
        return {day: [s["start"] if isinstance(s, dict) else str(s) for s in slots]
                for day, slots in sorted(data.items())}

    def book(self, start_utc: datetime, name: str, email: str, tz: str, topic: str) -> Booking:
        data = self._call("POST", "/bookings", BOOKINGS_VERSION, json={
            "start": start_utc.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "eventTypeId": self.event_type_id,
            "attendee": {"name": name, "email": email, "timeZone": tz},
            "metadata": {"source": "fulla-public", "topic": topic[:500]},
        })
        return Booking(uid=data["uid"], status=data.get("status", ""), start=data.get("start", ""))

    def get(self, uid: str) -> Booking:
        data = self._call("GET", f"/bookings/{uid}", BOOKINGS_VERSION)
        return Booking(uid=uid, status=data.get("status", ""), start=data.get("start", ""))

    def confirm(self, uid: str) -> None:
        self._call("POST", f"/bookings/{uid}/confirm", BOOKINGS_VERSION)

    def decline(self, uid: str, reason: str = "") -> None:
        self._call("POST", f"/bookings/{uid}/decline", BOOKINGS_VERSION, json={"reason": reason} if reason else {})
