"""A reminder is a run; the index says which are open, and for how long."""

from dataclasses import dataclass, field

import httpx

from fulla.norns_api import MessageResult, Run
from fulla.tools import manager_tools
from fulla.tools import reminders as rm


def _status_error(code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "http://norns/api/v1/runs/1")
    return httpx.HTTPStatusError(str(code), request=request, response=httpx.Response(code, request=request))


@dataclass
class FakeClient:
    statuses: dict = field(default_factory=dict)
    errors: dict = field(default_factory=dict)  # run id -> HTTP status Norns answers with
    cancelled: list = field(default_factory=list)
    next_run: int = 200

    def send_message(self, agent, content, *, conversation_key=None):
        self.next_run += 1
        return MessageResult(run_id=self.next_run, status="accepted", output=None)

    def get_run(self, run_id):
        if run_id in self.errors:
            raise _status_error(self.errors[run_id])
        return Run(run_id=run_id, status=self.statuses.get(run_id, "running"), output=None, agent_id=3,
                   trigger_type="message", inserted_at="2026-10-16T05:00:00Z")

    def cancel_run(self, run_id):
        if self.errors.get(run_id) == 500:
            raise _status_error(500)
        self.cancelled.append(run_id)
        return self.errors.get(run_id) != 404


def setup(tmp_path):
    client = FakeClient()
    rm.init(client=client, api=client, data_dir=tmp_path, timezone="America/Vancouver")
    return client


def test_a_reminder_whose_run_norns_does_not_have_is_said_lost_once_then_forgotten(tmp_path):
    """Run 220 was started on a tenant Fulla has since left. Norns answered 404
    for it, the list kept it as "status unknown", and the morning brief asked
    about a finished set of slides every day for three weeks. It is not dropped without
    a word either: a reminder that will never fire is worth one line."""
    client = setup(tmp_path)
    rm.schedule_reminder.handler("Finish the slides", "2026-10-16T09:00")
    rm.schedule_reminder.handler("Call the dentist", "2026-11-09T09:00")
    client.errors = {201: 404}
    out = rm.list_reminders.handler()
    assert "run 201: Finish the slides" in out and "LOST" in out.splitlines()[0]
    assert "run 202: Call the dentist" in out and "LOST" not in out.splitlines()[1]
    assert not rm.known(201) and rm.known(202)
    again = rm.list_reminders.handler()
    assert "Finish the slides" not in again and "run 202: Call the dentist" in again


def test_a_reminder_norns_cannot_answer_for_right_now_stays(tmp_path):
    client = setup(tmp_path)
    rm.schedule_reminder.handler("Call the dentist", "2026-11-09T09:00")
    client.errors = {201: 500}
    assert "run 201: Call the dentist" in rm.list_reminders.handler()
    assert "status unknown" in rm.list_reminders.handler() and rm.known(201)


def test_drop_cancels_the_run_and_forgets_it(tmp_path):
    client = setup(tmp_path)
    rm.schedule_reminder.handler("Finish the slides", "2026-10-16T09:00")
    assert rm.drop_reminder.handler(201) == "Closed: Finish the slides"
    assert client.cancelled == [201] and not rm.known(201)
    assert rm.drop_reminder.handler(201) == "No open reminder with run id 201."
    assert rm.list_reminders.handler() == "No open reminders."


def test_drop_forgets_a_run_norns_no_longer_has(tmp_path):
    client = setup(tmp_path)
    rm.schedule_reminder.handler("Finish the slides", "2026-10-16T09:00")
    client.errors = {201: 404}
    assert rm.drop_reminder.handler(201) == "Closed: Finish the slides"
    assert not rm.known(201)


def test_drop_keeps_a_reminder_it_could_not_cancel(tmp_path):
    client = setup(tmp_path)
    rm.schedule_reminder.handler("Call the dentist", "2026-11-09T09:00")
    client.errors = {201: 500}
    assert rm.drop_reminder.handler(201).startswith("Could not close run 201")
    assert rm.known(201)


def test_the_manager_holds_drop_reminder():
    assert "drop_reminder" in {t.name for t in manager_tools}


# Giving up: a reminder nobody answers closes on its own.

from datetime import UTC, datetime


def _at(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp).replace(tzinfo=UTC)


def test_a_reminder_unanswered_a_day_past_due_is_given_up(tmp_path):
    """Run 1365 asked about a fingerprinting appointment on Nov 25 and was
    still waiting two weeks later. A day of silence after it came due closes it."""
    client = setup(tmp_path)
    client.answers = {}
    client.last_answer_at = lambda run_id: client.answers.get(run_id, "")
    rm.schedule_reminder.handler("Head out to Bellingham", "2026-11-25T18:15+00:00")
    client.statuses = {201: "waiting"}
    assert rm.give_up_stale(_at("2026-11-26T18:00")) == []
    assert client.cancelled == [] and rm.known(201)
    assert rm.give_up_stale(_at("2026-11-26T18:30")) == ["Head out to Bellingham"]
    assert client.cancelled == [201] and not rm.known(201)


def test_a_snoozed_reminder_counts_from_the_last_answer(tmp_path):
    client = setup(tmp_path)
    client.answers = {201: "2026-11-27T09:00:00Z"}
    client.last_answer_at = lambda run_id: client.answers.get(run_id, "")
    rm.schedule_reminder.handler("Renew the passport", "2026-11-25T18:15+00:00")
    client.statuses = {201: "waiting"}
    assert rm.give_up_stale(_at("2026-11-27T20:00")) == []
    assert rm.give_up_stale(_at("2026-11-28T09:30")) == ["Renew the passport"]


def test_a_sleeping_or_finished_reminder_is_not_given_up(tmp_path):
    """Still asleep on a long snooze, or already closed: not the sweep's business."""
    client = setup(tmp_path)
    client.last_answer_at = lambda run_id: ""
    rm.schedule_reminder.handler("Water the plants", "2026-11-01T09:00")
    client.statuses = {201: "running"}
    assert rm.give_up_stale(_at("2026-12-09T00:00")) == [] and rm.known(201)


def test_a_reminder_norns_cannot_answer_for_is_kept_and_a_gone_one_dropped(tmp_path):
    client = setup(tmp_path)
    client.last_answer_at = lambda run_id: ""
    rm.schedule_reminder.handler("Call the dentist", "2026-11-01T09:00")
    rm.schedule_reminder.handler("Book the car in", "2026-11-01T10:00")
    client.errors = {201: 500, 202: 404}
    assert rm.give_up_stale(_at("2026-12-09T00:00")) == ["Book the car in"]
    assert rm.known(201) and not rm.known(202)


def test_the_sweep_stops_when_told():
    import threading
    stop = threading.Event()
    stop.set()
    rm.sweep_forever(stop, every=0)  # one pass (it may fail uninitialised and is caught), then returns


def test_last_answer_at_reads_the_newest_ask_human_result():
    from fulla.norns_api import NornsApi
    events = [
        {"sequence": 3, "event_type": "tool_result", "payload": {"name": "ask_human"}, "inserted_at": "2026-11-25T19:00:00Z"},
        {"sequence": 5, "event_type": "waiting_for_user", "payload": {}, "inserted_at": "2026-12-09T15:00:00Z"},
        {"sequence": 4, "event_type": "tool_result", "payload": {"name": "wait"}, "inserted_at": "2026-11-25T20:00:00Z"},
    ]

    def handler(request):
        return httpx.Response(200, json={"data": events if request.url.path.endswith("/1/events") else []})

    api = NornsApi("http://norns", "k")
    api._http = httpx.Client(base_url="http://norns", transport=httpx.MockTransport(handler))
    assert api.last_answer_at(1) == "2026-11-25T19:00:00Z"
    assert api.last_answer_at(2) == ""
