"""What Fulla does when the owner's phone says they moved.

`LocationStore.record` tells its listeners about each fix and crossing it
keeps; `ZoneFollower` is the one `main.py` adds. On a fix it works out the
zone (`tzfind.zone_at`). When that keeps a different clock from the zone
the owner was in, the owner has travelled:

1. The zone is kept (`LocationStore.set_zone`), so `here.zone()` answers
   with it: `now`, reminders and the prompt's times are local at once.
2. Every local timer of the manager's moves to the new zone (`timezone` in
   Norns), so the 7:30 brief is 7:30 local. A timer the owner tied to one
   zone ("4pm Pacific", `schedule.Pins`) stays.
3. The prompt is pushed again, since it names the zone.
4. `owner.zone_changed` goes to Norns, which starts any event timer the
   owner set on it ("when I land somewhere, tell me what's on tomorrow").

Moving the timers is code, not a model turn: it must happen even when the
model is slow, and needs no judgement. The event is for what does.

A region crossing posts `owner.arrived` or `owner.left` with the place, for
"remind me when I get home". Nothing posts coordinates: an event becomes a
message in a run's history, and the zone and place name are all a timer
needs.

All of it needs a Norns with trigger zones and events
(`NornsApi.supports_events`); without one the zone is still kept, so the
owner's own clock is right, and the timers are left as they are.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx

from fulla import here, tzfind
from fulla.location import Fix, LocationStore, Transition
from fulla.schedule import EVENTS, Pins

log = logging.getLogger(__name__)

# A fix older than this says where the owner was, not where they are: a
# queue OwnTracks flushes after a day offline must not move the timers.
FRESH = timedelta(hours=6)
# A fix this rough could be in the next zone over.
MAX_ACCURACY_M = 20_000


class ZoneFollower:
    def __init__(self, *, store: LocationStore, api, agent: str = "fulla",
                 pins: Pins | None = None, push_prompt: Callable[[], None] | None = None,
                 background: bool = True,
                 now: Callable[[], datetime] = lambda: datetime.now(UTC)):
        self.store = store
        self.api = api
        self.agent = agent
        self.pins = pins or Pins()
        self.push_prompt = push_prompt
        self.background = background
        self.now = now
        self._lock = threading.Lock()

    def __call__(self, item: Fix | Transition) -> None:
        """A listener for `LocationStore`: never slows the phone's request."""
        if self.background:
            threading.Thread(target=self.handle, args=(item,), daemon=True).start()
        else:
            self.handle(item)

    def handle(self, item: Fix | Transition) -> None:
        with self._lock:  # one move at a time; fixes can arrive back to back
            try:
                if isinstance(item, Fix):
                    self.on_fix(item)
                else:
                    self.on_transition(item)
            except Exception:
                log.exception("following a location change failed")

    def on_fix(self, fix: Fix) -> str | None:
        """The new zone if the owner changed zones on this fix, else None."""
        if fix.accuracy_m is not None and fix.accuracy_m > MAX_ACCURACY_M:
            return None
        if self.now() - datetime.fromisoformat(fix.at) > FRESH:
            return None
        new = tzfind.zone_at(fix.lat, fix.lon)
        old = self.store.zone or here.home()
        if new is None or tzfind.same_clock(old, new):
            return None
        log.info("owner moved from %s to %s", old, new)
        self.store.set_zone(new)
        events = self._events()
        moved = self.move_timers(new) if events else []
        if self.push_prompt is not None:
            try:
                self.push_prompt()
            except Exception:
                log.exception("pushing the prompt after a zone change failed")
        if events:
            self._post(EVENTS["zone"], {"from": old, "to": new, "home": here.home(),
                                        "at_home": tzfind.same_clock(new, here.home()),
                                        "timers_moved": moved})
        return new

    def on_transition(self, t: Transition) -> None:
        if not self._events():
            return
        event = EVENTS["arrive"] if t.event == "enter" else EVENTS["leave"]
        self._post(event, {"place": t.place.strip().lower(), "at": t.at})

    def move_timers(self, new: str) -> list[str]:
        """Re-point every local schedule of the manager's not pinned to a zone
        (`Pins`) to `new`; the names moved. Every one, not only those on the
        old zone: one left behind by a move that failed halfway catches up."""
        agent_id = self.api.get_agent(self.agent).id
        moved = []
        for t in self.api.list_triggers(agent_id):
            if t.kind == "schedule" and t.local and t.name not in self.pins and t.timezone != new:
                self.api.update_trigger(t.id, timezone=new)
                moved.append(t.name)
        if moved:
            log.info("moved %d timers to %s: %s", len(moved), new, ", ".join(moved))
        return moved

    def _events(self) -> bool:
        try:
            return self.api.supports_events()
        except Exception:
            return False

    def _post(self, event: str, payload: dict) -> None:
        try:
            answer = self.api.post_event(event, payload)
            log.info("event %s: %d fired, %d skipped", event, len(answer.get("fired", [])),
                     len(answer.get("skipped", [])))
        except httpx.HTTPError as e:
            log.warning("event %s not delivered: %s", event, e)
