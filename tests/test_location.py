"""The owner's location: OwnTracks payloads, the store, the /location route,
Telegram shares, and what `where_is_owner` says."""

import base64
import threading
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from fulla.location import Fix, LocationStore, Transition, distance_m, parse_owntracks
from fulla.server import location_authorized, location_credential, serve
from fulla.telegram import parse_update
from fulla.tools import clock
from fulla.tools import location as location_tools
from fulla.transport import Inbound
from tests.test_channel import make
from tests.test_server import NORNS_SECRET, FakeChannel

TOKEN = "loc-token"
T0 = 1_764_770_000  # 2025-12-03 13:53:20 UTC


def owntracks(**over):
    payload = {"_type": "location", "lat": 43.6532, "lon": -79.3832, "acc": 12, "tst": T0,
               "batt": 80, "inregions": ["Home"], "t": "u"}
    return payload | over


def basic(password, user="phone"):
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


# ------------------------------------------------------------------ parsing


def test_a_location_payload_is_a_fix():
    fix = parse_owntracks(owntracks())
    assert fix == Fix(lat=43.6532, lon=-79.3832, at="2025-12-03T13:53:20+00:00", source="owntracks",
                      accuracy_m=12.0, regions=["Home"], battery=80)


def test_a_transition_payload_is_a_crossing():
    t = parse_owntracks({"_type": "transition", "event": "leave", "desc": "Home", "tst": T0,
                         "lat": 1, "lon": 2, "wtst": 1})
    assert t == Transition(event="leave", place="Home", at="2025-12-03T13:53:20+00:00")


def test_other_kinds_are_ignored_and_bad_ones_refused():
    assert parse_owntracks({"_type": "waypoints", "waypoints": []}) is None
    assert parse_owntracks({"_type": "lwt"}) is None
    with pytest.raises(ValueError):
        parse_owntracks({"_type": "location", "lat": 1})
    with pytest.raises(ValueError):
        parse_owntracks(owntracks(lat=200))
    with pytest.raises(ValueError):
        parse_owntracks({"_type": "transition", "event": "wander", "desc": "Home", "tst": T0})


def test_distance():
    # Toronto City Hall to Union Station, about 750 m.
    assert 650 < distance_m(43.6534, -79.3841, 43.6453, -79.3806) < 1000


# -------------------------------------------------------------------- store


def fix_at(epoch, **over):
    return parse_owntracks(owntracks(tst=epoch, **over))


def test_a_late_old_fix_does_not_replace_a_fresh_one(tmp_path):
    """OwnTracks sends what it queued offline, oldest first, after newer ones may have landed."""
    store = LocationStore(tmp_path / "location.json")
    assert store.record(fix_at(T0 + 60, lat=1.0))
    assert not store.record(fix_at(T0, lat=2.0))
    assert store.latest.lat == 1.0
    assert LocationStore(tmp_path / "location.json").latest.lat == 1.0


def test_crossings_are_kept_once_and_capped(tmp_path):
    store = LocationStore(tmp_path / "location.json")
    t = Transition(event="enter", place="Home", at="2025-12-03T10:00:00+00:00")
    assert store.record(t)
    assert not store.record(t)
    for i in range(30):
        store.record(Transition(event="leave", place="Gym", at=f"2025-12-04T10:{i:02d}:00+00:00"))
    assert len(store.transitions) == 20
    assert store.transitions[-1].at == "2025-12-04T10:29:00+00:00"


def test_places_and_forget(tmp_path):
    store = LocationStore(tmp_path / "location.json")
    with pytest.raises(ValueError):
        store.save_place("gym")
    store.record(fix_at(T0))
    store.record(Transition(event="enter", place="Home", at="2025-12-03T10:00:00+00:00"))
    store.save_place("Gym", 80)
    store.save_place("gym", 100)  # same name, replaced
    assert [(p.name, p.radius_m) for p in store.places] == [("gym", 100)]
    store.forget()
    again = LocationStore(tmp_path / "location.json")
    assert again.latest is None and again.transitions == []
    assert [p.name for p in again.places] == ["gym"]
    assert again.drop_place("GYM") and not again.drop_place("gym")


# -------------------------------------------------------------------- route


@pytest.fixture
def location_server(tmp_path):
    store = LocationStore(tmp_path / "location.json")
    srv = serve(FakeChannel(), port=0, telegram_secret="", norns_secret=NORNS_SECRET,
                location_token=TOKEN, on_location=store.record)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield store, httpx.Client(base_url=f"http://127.0.0.1:{srv.server_port}")
    srv.shutdown()


def test_owntracks_posts_with_basic_auth_are_recorded(location_server):
    store, http = location_server
    resp = http.post("/location", json=owntracks(), headers={"Authorization": basic(TOKEN)})
    assert resp.status_code == 200 and resp.json() == []
    assert store.latest.regions == ["Home"]
    http.post("/location", json={"_type": "transition", "event": "leave", "desc": "Home", "tst": T0 + 5},
              headers={"Authorization": f"Bearer {TOKEN}"})
    assert [t.event for t in store.transitions] == ["leave"]


def test_location_needs_the_token(location_server):
    store, http = location_server
    assert http.post("/location", json=owntracks()).status_code == 401
    assert http.post("/location", json=owntracks(), headers={"Authorization": basic("nope")}).status_code == 401
    assert http.post("/location", json=owntracks(), headers={"Authorization": "Bearer nope"}).status_code == 401
    assert store.latest is None


def test_a_payload_we_cannot_read_is_answered_so_the_phone_does_not_resend_it(location_server):
    store, http = location_server
    resp = http.post("/location", content=b"{not json", headers={"Authorization": basic(TOKEN)})
    assert resp.status_code == 200 and resp.json() == []
    assert store.latest is None


def test_the_route_is_absent_without_a_token(tmp_path):
    srv = serve(FakeChannel(), port=0, telegram_secret="", norns_secret=NORNS_SECRET)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        http = httpx.Client(base_url=f"http://127.0.0.1:{srv.server_port}")
        assert http.post("/location", json=owntracks(), headers={"Authorization": basic(TOKEN)}).status_code == 404
    finally:
        srv.shutdown()


def test_location_authorized():
    assert location_authorized(basic(TOKEN), TOKEN)
    assert location_authorized(basic(TOKEN, user=""), TOKEN)
    assert location_authorized(f"bearer {TOKEN}", TOKEN)
    assert not location_authorized(basic(TOKEN), "")
    assert not location_authorized("Basic !!!", TOKEN)
    assert not location_authorized(TOKEN, TOKEN)
    assert location_authorized(basic(f" {TOKEN}\n"), TOKEN)  # pasted with whitespace


def test_location_credential_says_how_it_failed():
    assert location_credential("") == ("no Authorization header", None)
    assert location_credential("Digest abc") == ("unknown scheme", None)
    assert location_credential("Basic !!!") == ("unreadable Basic", None)
    assert location_credential(basic("abc", user="")) == ("basic", "abc")


# ----------------------------------------------------------------- telegram


def tg_location(edited=False, user=7, chat_type="private", live=None):
    m = {"message_id": 5, "date": T0, "edit_date": T0 + 30, "from": {"id": user},
         "chat": {"id": user if chat_type == "private" else -100, "type": chat_type},
         "location": {"latitude": 43.65, "longitude": -79.38, "horizontal_accuracy": 20.0}}
    if live:
        m["location"]["live_period"] = live
    return {"update_id": 1, ("edited_message" if edited else "message"): m}


def test_a_shared_location_is_a_message_with_its_coordinates():
    inbound = parse_update(tg_location(live=900))
    assert inbound.kind == "text" and inbound.location == (43.65, -79.38, 20.0)
    assert "43.65, -79.38" in inbound.text and "live" in inbound.text


def test_a_live_location_moving_is_not_a_message():
    inbound = parse_update(tg_location(edited=True))
    assert inbound.kind == "location" and inbound.date == T0 + 30
    assert parse_update({"update_id": 2, "edited_message": {"message_id": 5, "text": "typo fixed",
                                                            "chat": {"id": 7}, "from": {"id": 7}}}) is None


def test_the_channel_keeps_the_owners_live_location_and_nobody_elses(tmp_path):
    ch, tg, _client = make(tmp_path)
    store = ch.location = LocationStore(tmp_path / "location.json")
    ch.handle(Inbound(kind="location", transport="telegram", user_id=99, chat_id=99,
                      location=(1.0, 2.0, None), date=T0))
    assert store.latest is None
    ch.handle(Inbound(kind="location", transport="telegram", user_id=7, chat_id=-100, group=True,
                      location=(1.0, 2.0, None), date=T0))
    assert store.latest is None
    ch.handle(parse_update(tg_location(edited=True)))
    assert store.latest is not None
    assert store.latest.source == "telegram" and store.latest.lat == 43.65
    assert tg.sent == []


# --------------------------------------------------------------------- tool


@pytest.fixture
def tool_store(tmp_path):
    store = LocationStore(tmp_path / "location.json")
    clock.init(timezone="America/Toronto")
    location_tools.init(store=store)
    yield store
    location_tools.init(store=None)


def test_where_is_owner_with_nothing_yet(tool_store):
    assert "No location yet" in location_tools.describe()


def test_where_is_owner_names_the_place_and_the_age(tool_store):
    now = datetime.now(UTC)
    tool_store.record(parse_owntracks(owntracks(tst=int((now - timedelta(minutes=12)).timestamp()), inregions=[])))
    tool_store.save_place("Home")
    tool_store.record(Transition(event="enter", place="Home", at=(now - timedelta(minutes=13)).isoformat()))
    text = location_tools.describe()
    assert text.startswith("Last known: at Home (43.65320, -79.38320, within 12 m), 12 min ago")
    assert "arrived at Home" in text and "Named places: Home." in text
    assert "old" not in text


def test_where_is_owner_says_when_it_is_old_and_how_far(tool_store):
    tool_store.places = []
    tool_store.record(Fix(lat=43.6532, lon=-79.3832, at="2025-01-01T00:00:00+00:00", source="telegram"))
    tool_store.save_place("Home")
    tool_store.record(Fix(lat=43.6632, lon=-79.3832, at="2025-01-01T00:01:00+00:00", source="telegram",
                          battery=9))
    text = location_tools.describe()
    assert "about 1.1 km from Home" in text
    assert "That is old" in text and "battery was at 9%" in text


def test_the_location_tools_are_the_managers_alone():
    from fulla import tools
    names = {"where_is_owner", "save_place", "drop_place", "forget_location"}
    assert names <= {t.name for t in tools.manager_tools}
    assert not names & {t.name for t in tools.social_tools}
    for tool_set in tools.GROUP_TOOL_SETS.values():
        assert not names & {t.name for t in tool_set}
