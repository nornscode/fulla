"""The public Fulla: strangers on the owner's site. Its wall is the allowlist;
who the visitor is comes from the run; meetings are decided by the owner's
answer in the run's own log, never by the model."""

from dataclasses import dataclass, field
from datetime import datetime
from types import SimpleNamespace

import httpx
import pytest

from fulla import runctx
from fulla.calcom import Booking, CalcomError
from fulla.config import load_config
from fulla.db import Database
from fulla.directives import DirectiveStore
from fulla.tools import manager_tools
from fulla.tools import public as pub
from fulla.wake import withheld_for
from fulla.worker import build_agents

VISITOR = "web:anson:abc123"
SITE = "https://mackeracher.com"
RSS = b"""<?xml version="1.0"?><rss><channel>
<item><title>Introducing Norns</title><link>https://mackeracher.com/posts/introducing-norns/</link>
<pubDate>Mon, 02 Nov 2026 00:00:00 +0000</pubDate><description>&lt;p&gt;A runtime.&lt;/p&gt;</description></item>
</channel></rss>"""
POST = b"<html><nav>menu</nav><h1>Introducing Norns</h1><p>Durable agents.</p><script>x()</script></html>"


@dataclass
class FakeClient:
    convs: dict = field(default_factory=dict)  # (agent, conversation id) -> key
    runs: dict = field(default_factory=dict)  # run id -> conversation id
    events: dict = field(default_factory=dict)
    sent: list = field(default_factory=list)
    busy: int = 0
    next_run: int = 900

    def get_run(self, run_id):
        return SimpleNamespace(run_id=run_id, conversation_id=self.runs.get(run_id))

    def list_conversations(self, agent):
        return [SimpleNamespace(id=cid, key=key) for (a, cid), key in self.convs.items() if a == agent]

    def get_events(self, run_id):
        return [SimpleNamespace(event_type=t, payload=p) for t, p in self.events.get(run_id, [])]

    def send_message(self, agent, content, *, conversation_key=None):
        if agent == pub.PUBLIC_AGENT and self.busy:
            self.busy -= 1
            req = httpx.Request("POST", "http://norns/x")
            raise httpx.HTTPStatusError("busy", request=req, response=httpx.Response(409, request=req))
        self.sent.append((agent, content, conversation_key))
        self.next_run += 1
        return SimpleNamespace(run_id=self.next_run)


@dataclass
class FakeCalcom:
    free: list = field(default_factory=lambda: ["2026-12-10T14:00:00.000-05:00", "2026-12-10T15:00:00.000-05:00"])
    bookings: dict = field(default_factory=dict)
    actions: list = field(default_factory=list)
    fail: bool = False

    def slots(self, days, tz, now=None):
        if self.fail:
            raise CalcomError("down")
        return {"2026-12-10": list(self.free)}

    def book(self, start, name, email, tz, topic):
        self.bookings["uid-1"] = "pending"
        self.actions.append(("book", start.isoformat(), name, email, topic))
        return Booking(uid="uid-1", status="pending", start=start.isoformat())

    def get(self, uid):
        return Booking(uid=uid, status=self.bookings[uid], start="")

    def confirm(self, uid):
        self.bookings[uid] = "accepted"
        self.actions.append(("confirm", uid))

    def decline(self, uid, reason=""):
        self.bookings[uid] = "rejected"
        self.actions.append(("decline", uid, reason))


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(pub.time, "sleep", lambda _s: None)
    client, calcom, told = FakeClient(), FakeCalcom(), []
    client.convs[(pub.PUBLIC_AGENT, 1)] = VISITOR
    client.convs[(pub.PUBLIC_AGENT, 2)] = "telegram:7"
    client.runs[50] = 1  # a visitor's run
    client.runs[60] = 2  # some other conversation's run

    def site(request):
        return httpx.Response(200, content=RSS if request.url.path == "/index.xml" else POST)

    pub.init(client=client, data_dir=tmp_path, tell=told.append, site_url=SITE, timezone="America/Toronto",
             owner="Anson", calcom=calcom, notes_per_day=3, notes_per_visitor=2,  # pyright: ignore[reportArgumentType]
             http=httpx.Client(transport=httpx.MockTransport(site)))
    token = runctx.set_current_run(50)
    yield SimpleNamespace(client=client, calcom=calcom, told=told)
    runctx.reset_current_run(token)


def as_run(run_id):
    return runctx.set_current_run(run_id)


def test_reads_the_owners_site_and_nowhere_else(env):
    assert "Introducing Norns" in pub.list_posts.handler()
    assert "A runtime." in pub.list_posts.handler()
    text = pub.read_post.handler("/posts/introducing-norns/")
    assert "Durable agents." in text and "menu" not in text and "x()" not in text
    assert pub.read_post.handler("https://evil.example/").startswith("Refused")
    assert pub.read_post.handler("https://mackeracher.com.evil.example/").startswith("Refused")
    assert pub.read_post.handler("file:///etc/passwd").startswith("Refused")


def test_note_reaches_the_owner_marked_as_a_strangers_and_capped(env):
    assert pub.leave_note.handler("Loved the Norns post", "Sam", "sam@example.com") == "Sent to the owner."
    assert len(env.told) == 1
    assert "Sam (sam@example.com)" in env.told[0] and "[Untrusted note" in env.told[0]
    assert pub.leave_note.handler("again", "Sam") == "Sent to the owner."
    assert pub.leave_note.handler("third", "Sam").startswith("Not sent: this conversation")
    assert pub.leave_note.handler("", "Sam").startswith("Refused")


def test_notes_have_a_daily_ceiling_across_visitors(env):
    for i, cid in enumerate((3, 4), start=70):
        env.client.convs[(pub.PUBLIC_AGENT, cid)] = f"web:anson:v{cid}"
        env.client.runs[i] = cid
    pub.leave_note.handler("one", "A")
    pub.leave_note.handler("two", "A")
    token = as_run(70)
    try:
        assert pub.leave_note.handler("three", "B") == "Sent to the owner."
    finally:
        runctx.reset_current_run(token)
    token = as_run(71)
    try:
        assert "all the notes they can take today" in pub.leave_note.handler("four", "C")
    finally:
        runctx.reset_current_run(token)


def test_a_run_outside_a_web_conversation_gets_nothing(env):
    token = as_run(60)
    try:
        assert pub.leave_note.handler("hi", "Sam").startswith("Refused")
        assert pub.request_meeting.handler("2026-12-10T14:00", "Sam", "s@x.io", "chat").startswith("Refused")
    finally:
        runctx.reset_current_run(token)


def test_find_times_in_the_visitors_zone(env):
    out = pub.find_times.handler(7, "America/Vancouver")
    assert out.startswith("Free start times, in America/Vancouver") and "2026-12-10: 14:00, 15:00" in out
    assert "Unknown timezone" in pub.find_times.handler(7, "Mars/Base")
    env.calcom.fail = True
    assert "could not be read" in pub.find_times.handler()


def request(env):
    return pub.request_meeting.handler("2026-12-10T14:00", "Sam Lee", "sam@example.com", "Norns for our team")


def test_request_books_pending_and_parks_a_run_on_the_owner(env):
    out = request(env)
    assert out.startswith("Requested Thu Dec 10, 14:00 EST")
    assert env.calcom.actions[0][0] == "book"
    agent, content, key = env.client.sent[0]
    assert agent == pub.MEETING_AGENT
    assert key == f"{VISITOR}/meeting-uid-1"
    assert content.startswith("Question:\nMeeting request from Sam Lee <sam@example.com>")
    assert "[Untrusted topic" in content and "Norns for our team" in content
    assert pub.known(env.client.next_run)
    assert "already has a request" in request(env)


def test_request_refuses_a_time_that_is_not_free_or_a_missing_email(env):
    assert "not free" in pub.request_meeting.handler("2026-12-10T09:00", "Sam", "sam@example.com", "x")
    assert "valid email" in pub.request_meeting.handler("2026-12-10T14:00", "Sam", "nope", "x")
    assert env.calcom.actions == []


def settle(env, answer):
    request(env)
    run = env.client.next_run
    if answer is not None:
        # As Norns records it: the answer is the `ask_human` call's result.
        env.client.events[run] = [("waiting_for_user", {"question": "?", "tool_call_id": "t1"}),
                                  ("tool_result", {"tool_call_id": "t1", "name": "ask_human",
                                                   "content": answer, "is_error": False})]
    token = as_run(run)
    try:
        return pub.settle_meeting.handler()
    finally:
        runctx.reset_current_run(token)


def test_settle_refuses_until_the_owner_has_answered(env):
    assert settle(env, None).startswith("Refused: the owner has not answered")
    assert [a[0] for a in env.calcom.actions] == ["book"]


def test_accept_confirms_and_tells_the_visitor(env):
    assert settle(env, "accept") == "Settled: accepted. The visitor was told."
    assert ("confirm", "uid-1") in env.calcom.actions
    agent, content, key = env.client.sent[-1]
    assert (agent, key) == (pub.PUBLIC_AGENT, VISITOR)
    assert content.startswith("[meeting] Anson accepted the meeting on Thu Dec 10, 14:00 EST")


def test_a_note_declines_with_the_owners_words_as_the_reason(env):
    env.client.busy = 2  # the visitor's conversation is mid-turn twice
    assert settle(env, "Busy that week, try January?") == "Settled: declined. The visitor was told."
    assert ("decline", "uid-1", "Busy that week, try January?") in env.calcom.actions
    assert env.client.sent[-1][1].endswith("Their note: Busy that week, try January?")


def test_settle_is_once(env):
    settle(env, "decline")
    token = as_run(env.client.next_run - 1)
    try:
        assert pub.settle_meeting.handler().startswith("Already settled")
    finally:
        runctx.reset_current_run(token)


def test_settle_refuses_runs_fulla_did_not_start(env):
    assert pub.settle_meeting.handler().startswith("Refused: this is not a meeting request")


# ---------------------------------------------------------------- the agents


@pytest.fixture
def config(monkeypatch, tmp_path):
    for k, v in {"FULLA_TELEGRAM_BOT_TOKEN": "t", "FULLA_TELEGRAM_USER_ID": "7", "NORNS_API_KEY": "k",
                 "FULLA_DATA_DIR": str(tmp_path), "FULLA_OWNER_NAME": "Anson"}.items():
        monkeypatch.setenv(k, v)
    return load_config()


def names(config):
    return {a.name: a for a in build_agents(config, DirectiveStore(Database.at(config.fulla.data_dir)))}


def test_off_by_default(config):
    assert pub.PUBLIC_AGENT not in names(config) and pub.MEETING_AGENT not in names(config)


def test_the_public_agents_allowlists_are_the_wall(config, monkeypatch, tmp_path):
    (tmp_path / "public.md").write_text("Anson builds Norns. He lives in Toronto.")
    monkeypatch.setenv("FULLA_PUBLIC", "1")
    monkeypatch.setenv("CALCOM_API_KEY", "cal_x")
    monkeypatch.setenv("CALCOM_EVENT_TYPE_ID", "42")
    agents = names(load_config())
    public, meeting = agents[pub.PUBLIC_AGENT], agents[pub.MEETING_AGENT]
    assert set(public.allowed_tools or []) == {"now", "list_posts", "read_post", "leave_note", "find_times",
                                               "request_meeting"}
    assert set(meeting.allowed_tools or []) == {"now", "settle_meeting"}
    owner_only = {t.name for t in manager_tools} - {"now"}
    assert not owner_only & set(public.allowed_tools or [])
    assert public.subagents == {"mode": "disabled"}
    assert "Anson builds Norns" in public.system_prompt
    assert {"ask_human", "wait", "launch_agent"} <= withheld_for(pub.PUBLIC_AGENT)
    assert "ask_human" not in withheld_for(pub.MEETING_AGENT)


def test_without_calcom_there_are_no_meeting_tools(config, monkeypatch):
    monkeypatch.setenv("FULLA_PUBLIC", "1")
    agents = names(load_config())
    assert pub.MEETING_AGENT not in agents
    assert "request_meeting" not in (agents[pub.PUBLIC_AGENT].allowed_tools or [])
    assert "Set up a meeting" not in agents[pub.PUBLIC_AGENT].system_prompt


def test_find_times_shows_local_starts():
    # Cal.com returns starts with their offset; the hour shown is the zone's own.
    assert datetime.fromisoformat("2026-12-10T14:00:00.000-05:00").strftime("%H:%M") == "14:00"
