"""Fulla declared as one realm definition: families and ways in."""

from fulla import main
from fulla.db import Database
from fulla.directives import DirectiveStore
from fulla.worker import GROUP_FAMILY, MANAGER_AGENT, SOCIAL_AGENT, build_agents, channels
from tests.test_group_coding import config, stores  # noqa: F401  (fixture)


def test_group_agents_share_a_family_and_every_messenger_reaches_them(tmp_path, config):  # noqa: F811
    store, testing, other = stores(tmp_path)
    agents = build_agents(config, DirectiveStore(Database.at(tmp_path)), groups=[testing, other], store=store)

    grouped = sorted(a.name for a in agents if a.family == GROUP_FAMILY)
    assert len(grouped) == 2
    assert all(a.family is None for a in agents if a.name in (MANAGER_AGENT, SOCIAL_AGENT))
    assert channels(config, agents) == {"telegram": [MANAGER_AGENT, SOCIAL_AGENT, *grouped]}


def test_the_worker_pushes_a_definition_only_when_a_realm_is_named(tmp_path, config, monkeypatch):  # noqa: F811
    seen = {}

    class Recording:
        def __init__(self, *args, **kwargs):
            pass

        def run(self, agents, **kwargs):
            seen.update(kwargs)

    monkeypatch.setattr(main, "ServingNorns", Recording)
    agents = lambda: build_agents(config, DirectiveStore(Database.at(tmp_path)))
    hosts = type("H", (), {"names": staticmethod(list)})()

    monkeypatch.delenv("NORNS_REALM", raising=False)
    main._run_worker(config, agents, hosts, None)
    assert seen["realm"] is None and seen["channels"] is None

    monkeypatch.setenv("NORNS_REALM", "fulla")
    main._run_worker(config, agents, hosts, None)
    assert seen["realm"] == "fulla"
    assert seen["channels"]["telegram"][0] == MANAGER_AGENT
