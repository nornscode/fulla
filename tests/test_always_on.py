"""Fulla's worker is always connected: one join, as `fulla`, draining inside Fly's kill timeout."""

import re
import tomllib
from pathlib import Path

from fulla import main
from fulla.config import load_config
from fulla.wake import ServingNorns

ROOT = Path(__file__).resolve().parent.parent


class Hosts:
    def names(self):
        return []


def _joins(monkeypatch, **env):
    monkeypatch.setenv("FULLA_TELEGRAM_BOT_TOKEN", "t")
    monkeypatch.setenv("FULLA_TELEGRAM_USER_ID", "7")
    monkeypatch.setenv("NORNS_API_KEY", "k")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    joins = []
    monkeypatch.setattr(ServingNorns, "run", lambda self, agents, **kw: joins.append((agents, kw)))
    return load_config(), joins


def test_production_joins_once_as_fulla_and_drains_before_fly_kills_it(monkeypatch):
    monkeypatch.delenv("NORNS_WORKER_ID", raising=False)
    monkeypatch.delenv("NORNS_SHUTDOWN_TIMEOUT", raising=False)
    monkeypatch.delenv("NORNS_REALM", raising=False)
    config, joins = _joins(monkeypatch)
    built = []
    main._run_worker(config, lambda: built.append(1) or ["agents"], Hosts(), None,  # pyright: ignore[reportArgumentType]
                     worker_id="fulla")
    assert built == [1] and joins == [(["agents"], {"worker_id": "fulla", "shutdown_timeout": 50.0,
                                                    "realm": None, "channels": None})]

    fly = tomllib.loads((ROOT / "fly.toml").read_text())
    kill = int(re.fullmatch(r"(\d+)s", fly["kill_timeout"]).group(1))  # pyright: ignore[reportOptionalMemberAccess]
    assert float(fly["env"]["NORNS_SHUTDOWN_TIMEOUT"]) < kill
    assert fly["env"]["NORNS_REALM"] == "fulla"  # production declares Fulla as one definition
    assert fly["http_service"]["min_machines_running"] == 1
    assert fly["http_service"]["auto_stop_machines"] == "off"


def test_a_local_run_never_answers_to_productions_worker_id(monkeypatch):
    monkeypatch.delenv("NORNS_WORKER_ID", raising=False)
    config, joins = _joins(monkeypatch)
    main._run_worker(config, list, Hosts(), None)  # pyright: ignore[reportArgumentType]
    assert joins[0][1]["worker_id"] is None  # the SDK makes one up
