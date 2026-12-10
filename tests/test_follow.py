"""Following the owner: the zone at a point, timers that keep local time, and
the events Fulla posts to Norns when the phone moves."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from fulla import here, schedule, tzfind
from fulla.follow import ZoneFollower
from fulla.location import Fix, LocationStore, Transition
from fulla.norns_api import NornsApi
from fulla.schedule import Pins, Trigger
from fulla.tools import clock
from fulla.tools import schedule as tool_mod
from fulla.tools.schedule import drop_trigger, list_triggers, set_trigger
from tests.test_schedule import KEY, FakeApi

NOW = datetime(2026, 12, 7, 15, 0, tzinfo=UTC)
OTTAWA = (45.42, -75.69)
VANCOUVER = (49.28, -123.12)


@pytest.fixture(autouse=True)
def _home():
    here.init(home="America/Vancouver")
    yield
    here.init(home="UTC")


class EventApi(FakeApi):
    def __init__(self, **kw):
        super().__init__(events=True, **kw)
        self.posted = []

    def post_event(self, event, payload):
        self.posted.append((event, payload))
        return {"fired": [], "skipped": []}


def fix(where, at=NOW, acc=30.0) -> Fix:
    return Fix(lat=where[0], lon=where[1], at=at.isoformat(timespec="seconds"), source="owntracks", accuracy_m=acc)


def follower(tmp_path, api, pins=None, pushed=None):
    store = LocationStore(tmp_path / "location.json")
    here.init(home="America/Vancouver", current=lambda: store.zone)
    f = ZoneFollower(store=store, api=api, pins=pins, background=False, now=lambda: NOW,
                     push_prompt=(lambda: pushed.append(1)) if pushed is not None else None)
    store.listeners.append(f)
    return store, f


def test_the_zone_at_a_point_is_the_nearest_principal_citys():
    assert tzfind.zone_at(*OTTAWA) == "America/Toronto"
    assert tzfind.zone_at(*VANCOUVER) == "America/Vancouver"
    assert tzfind.zone_at(51.5, -0.12) == "Europe/London"
    assert tzfind.same_clock("America/Toronto", "America/New_York")
    assert not tzfind.same_clock("America/Toronto", "America/Vancouver")
    assert not tzfind.same_clock("America/Regina", "America/Winnipeg")  # no DST in Saskatchewan
    rows = tzfind.parse_table("#c\tcoord\tTZ\nCA\t+4339-07923\tAmerica/Toronto\tEastern\n")
    assert rows == [(pytest.approx(43.65), pytest.approx(-79.3833, abs=1e-3), "America/Toronto")]


def test_crossing_into_eastern_moves_local_timers_and_tells_norns(tmp_path):
    api = EventApi()
    api.triggers += [
        Trigger(1, 10, "morning-brief", "30 7 * * 1-5", "[scheduled] morning brief", KEY, True,
                timezone="America/Vancouver"),
        Trigger(2, 10, "standup", "0 16 * * 1-5", "[scheduled] standup", KEY, True, timezone="America/Vancouver"),
        Trigger(3, 10, "old-utc", "30 14 * * *", "[scheduled] x", KEY, True),  # a UTC cron: left alone
        Trigger(4, 10, "on-zone", None, "[scheduled] y", KEY, True, kind="event", event="owner.zone_changed"),
        Trigger(5, 11, "someone-elses", "0 9 * * *", "z", None, True, timezone="America/Vancouver"),
    ]
    pins = Pins(tmp_path / "pins.json")
    pins.set("standup", True)  # "4pm Pacific": stays
    pushed = []
    store, _ = follower(tmp_path, api, pins, pushed)

    assert store.record(fix(OTTAWA))
    assert store.zone == "America/Toronto" and here.zone() == "America/Toronto" and here.away()
    assert [t.timezone for t in api.triggers] == ["America/Toronto", "America/Vancouver", "Etc/UTC",
                                                  "Etc/UTC", "America/Vancouver"]
    assert pushed == [1]
    ((event, payload),) = api.posted
    assert event == "owner.zone_changed"
    assert payload == {"from": "America/Vancouver", "to": "America/Toronto", "home": "America/Vancouver",
                       "at_home": False, "timers_moved": ["morning-brief"]}
    assert "lat" not in str(payload)
    # Another fix in the same zone changes nothing.
    assert store.record(fix((45.5, -73.57), at=NOW + timedelta(minutes=5)))  # Montreal
    assert len(api.posted) == 1
    # Home again: back on Pacific.
    assert store.record(fix(VANCOUVER, at=NOW + timedelta(hours=1)))
    assert store.zone == "America/Vancouver" and not here.away()
    assert api.triggers[0].timezone == "America/Vancouver"
    assert api.posted[-1][1]["at_home"] is True
    # The zone outlives a restart.
    assert LocationStore(tmp_path / "location.json").zone == "America/Vancouver"


def test_old_rough_or_same_clock_fixes_move_nothing(tmp_path):
    api = EventApi()
    store, f = follower(tmp_path, api)
    assert f.on_fix(fix(OTTAWA, at=NOW - timedelta(days=1))) is None  # a queue flushed after a day offline
    assert f.on_fix(fix(OTTAWA, acc=50_000)) is None
    assert f.on_fix(fix((47.6, -122.3))) is None  # Seattle keeps Vancouver's clock
    assert store.zone is None and api.posted == []


def test_a_norns_without_events_still_gets_the_owners_clock_right(tmp_path):
    api = FakeApi()  # events=False
    api.triggers.append(Trigger(1, 10, "morning-brief", "30 14 * * *", "[scheduled] morning brief", KEY, True))
    store, _ = follower(tmp_path, api)
    store.record(fix(OTTAWA))
    assert store.zone == "America/Toronto"
    assert clock.now.handler().endswith("America/Toronto)")
    assert api.calls == []


def test_region_crossings_become_events(tmp_path):
    api = EventApi()
    store, _ = follower(tmp_path, api)
    store.record(Transition(event="enter", place="Gym", at="2026-12-07T15:00:00+00:00"))
    store.record(Transition(event="leave", place="Home", at="2026-12-07T16:00:00+00:00"))
    assert api.posted == [("owner.arrived", {"place": "gym", "at": "2026-12-07T15:00:00+00:00"}),
                          ("owner.left", {"place": "home", "at": "2026-12-07T16:00:00+00:00"})]


def test_a_failing_follower_never_fails_the_phone(tmp_path):
    class Broken(EventApi):
        def get_agent(self, name):
            raise RuntimeError("down")

    store, _ = follower(tmp_path, Broken())
    assert store.record(fix(OTTAWA)) is True


@pytest.fixture
def zoned(tmp_path):
    api = EventApi()
    pins = Pins(tmp_path / "pins.json")
    tool_mod.init(api=api, conversation_key=KEY, tz="America/Vancouver", pins=pins)
    yield api, pins
    tool_mod.init(api=None, conversation_key="", tz="UTC")


def test_timers_are_local_and_follow_unless_tied_to_a_zone(zoned):
    api, pins = zoned
    assert set_trigger.handler("morning-brief", "7:30", "weekdays") == \
        "Set morning-brief: weekdays at 07:30; says: [scheduled] morning brief"
    brief = api.triggers[0]
    assert (brief.cron, brief.timezone, brief.kind) == ("30 7 * * 1-5", "America/Vancouver", "schedule")
    assert "morning-brief" not in pins

    assert set_trigger.handler("team-call", "4pm", "fri", "join the team call", tz="America/Toronto") == \
        "Set team-call: Fri at 16:00 America/Toronto time (stays there when you travel); says: [scheduled] join the team call"
    assert "team-call" in pins
    # Setting it again without a zone lets it follow again.
    set_trigger.handler("team-call", "4pm", "fri")
    assert "team-call" not in pins and api.triggers[1].timezone == "America/Vancouver"
    assert set_trigger.handler("x", "7", message="m", tz="Nowhere/Land").startswith("Unknown timezone")

    # Away, a new timer is set in the zone the owner is in.
    here.init(home="America/Vancouver", current=lambda: "America/Toronto")
    set_trigger.handler("gym", "6pm", "", "go to the gym")
    assert api.triggers[-1].timezone == "America/Toronto"
    out = list_triggers.handler()
    assert "gym: every day at 18:00\n" in out
    assert "morning-brief: weekdays at 07:30 America/Vancouver time" in out
    assert drop_trigger.handler("team-call") == "Dropped team-call."


def test_event_timers(zoned):
    api, _ = zoned
    assert set_trigger.handler("landed", message="tell me what's on tomorrow", on="zone change") == \
        "Set landed: when you move to another time zone; says: [scheduled] tell me what's on tomorrow"
    t = api.triggers[0]
    assert (t.kind, t.event, t.event_filter, t.cron) == ("event", "owner.zone_changed", {}, None)
    set_trigger.handler("gym-nudge", message="log the workout", on="arrive at the gym")
    assert api.triggers[1].event_filter == {"place": "the gym"}
    assert set_trigger.handler("gym-nudge", on="leave Gym").startswith("Changed gym-nudge: when you leave gym")
    assert set_trigger.handler("x", "7", message="m", on="zone change") == "A timer runs at times or on an event, not both."
    assert set_trigger.handler("morning-brief", on="zone change") == \
        "morning-brief is a scheduled turn; it runs at times, not on events."
    assert set_trigger.handler("y", message="m", on="sunrise").startswith("I can listen for")


def test_a_utc_timer_set_again_becomes_local(zoned):
    api, _ = zoned
    api.triggers.append(Trigger(6, 10, "morning-brief", "30 14 * * 1-5", "[scheduled] morning brief", KEY, True))
    assert "[a UTC timer: does not follow you" in list_triggers.handler()
    out = set_trigger.handler("morning-brief")
    t = api.triggers[0]
    assert (t.cron, t.timezone) == ("30 7 * * 1-5", "America/Vancouver")  # 14:30 UTC is 07:30 in Vancouver (UTC-7 all year since BC kept summer time)
    assert out.startswith("Changed morning-brief: weekdays at 07:30")


def test_without_zones_in_norns_timers_stay_utc_and_events_are_refused(tmp_path):
    api = FakeApi()
    tool_mod.init(api=api, conversation_key=KEY, tz="America/Vancouver")
    try:
        set_trigger.handler("b", "7:30", "", "m")
        assert api.triggers[0].timezone == "Etc/UTC" and api.triggers[0].cron.startswith("30 ")
        assert set_trigger.handler("c", message="m", on="zone change").startswith("My Norns can't do that yet")
    finally:
        tool_mod.init(api=None, conversation_key="", tz="UTC")


def test_the_client_probes_for_events_and_posts_them():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, request.read().decode()))
        return httpx.Response(202, json={"status": "accepted", "fired": [{"trigger_id": 1, "run_id": 2}], "skipped": []})

    api = NornsApi("http://norns", "k")
    api._http = httpx.Client(base_url="http://norns", transport=httpx.MockTransport(handler))
    assert api.supports_events() and api.supports_events()
    assert len(seen) == 1  # asked once
    assert api.post_event("owner.arrived", {"place": "gym"})["fired"] == [{"trigger_id": 1, "run_id": 2}]
    assert seen[-1] == ("/api/v2/events", '{"event":"owner.arrived","payload":{"place":"gym"}}')

    old = NornsApi("http://norns", "k")
    old._http = httpx.Client(base_url="http://norns",
                             transport=httpx.MockTransport(lambda r: httpx.Response(404, json={"error": "not found"})))
    assert old.supports_events() is False


def test_triggers_parse_zones_and_events():
    from fulla.norns_api import _parse_trigger
    t = _parse_trigger({"id": 1, "subagent_id": 10, "name": "n", "cron": None, "message": "m", "kind": "event",
                        "event": "owner.left", "event_filter": {"place": "home"}, "timezone": "Etc/UTC"})
    assert (t.kind, t.event, t.event_filter) == ("event", "owner.left", {"place": "home"})
    assert schedule.describe(t, "America/Vancouver") == "when you leave home"
