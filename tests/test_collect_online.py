from dataclasses import replace

import httpx
import pytest
from test_collect_apply import GED, env  # noqa: F401

from genea.collect.online import check_online
from genea.kb import KnowledgeBase
from genea.tools.base import ToolError


class Probe:
    def __init__(self, answers: dict[str, bool] | None = None, default: bool = True):
        self.answers, self.default, self.urls = answers or {}, default, []

    def __call__(self, url: str) -> bool:
        self.urls.append(url)
        return self.answers.get(url, self.default)


def _down(request):
    raise httpx.ConnectError("no route", request=request)


DOWN = httpx.MockTransport(_down)


def _linked(kb: KnowledgeBase, tmp_path) -> KnowledgeBase:
    key = tmp_path / "immich.key"
    key.write_text("k", encoding="utf-8")
    return KnowledgeBase(kb.root, replace(kb.settings, immich_url="http://pi:2283",
                                          immich_url_remote="https://pi.ts:2283", immich_key_file=str(key),
                                          perlite_url_remote="https://perlite.ts"))


def test_all_reachable_passes(env, tmp_path):  # noqa: F811
    probe = Probe()
    check_online(_linked(env.kb, tmp_path), GED, env.fake.transport, env.run, probe)
    assert "http://pi:2283/api/server/ping" in probe.urls and "https://perlite.ts" in probe.urls


def test_gramps_down_names_it(env):  # noqa: F811
    with pytest.raises(ToolError) as exc:
        check_online(env.kb, GED, DOWN, env.run, Probe())
    assert str(exc.value) == "Connect to the Pi (Gramps Web unreachable), then run collect again."


def test_all_down_one_message(env, tmp_path):  # noqa: F811
    with pytest.raises(ToolError) as exc:
        check_online(_linked(env.kb, tmp_path), GED, DOWN, env.run, Probe(default=False))
    assert "(Gramps Web, Immich, Perlite unreachable)" in str(exc.value)


def test_export_differs_from_main(env):  # noqa: F811
    env.fake.add("notes", {"handle": "nnew", "gramps_id": "N0099", "text": {"string": "made in Gramps Web"}})
    with pytest.raises(ToolError) as exc:
        check_online(env.kb, GED, env.fake.transport, env.run, Probe())
    assert "Gramps Web has changes that are not in main" in str(exc.value)
    assert f"genea snapshot {GED}" in str(exc.value)


def test_unconfigured_services_not_probed(env):  # noqa: F811
    probe = Probe()
    check_online(env.kb, GED, env.fake.transport, env.run, probe)
    assert probe.urls == []


def test_immich_remote_fallback(env, tmp_path):  # noqa: F811
    probe = Probe({"http://pi:2283/api/server/ping": False})
    check_online(_linked(env.kb, tmp_path), GED, env.fake.transport, env.run, probe)
    assert "https://pi.ts:2283/api/server/ping" in probe.urls


def test_immich_down_only(env, tmp_path):  # noqa: F811
    probe = Probe({"http://pi:2283/api/server/ping": False, "https://pi.ts:2283/api/server/ping": False})
    with pytest.raises(ToolError) as exc:
        check_online(_linked(env.kb, tmp_path), GED, env.fake.transport, env.run, probe)
    assert str(exc.value) == "Connect to the Pi (Immich unreachable), then run collect again."
