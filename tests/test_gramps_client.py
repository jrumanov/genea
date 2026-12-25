import json

import pytest

from fixtures.fake_gramps import FakeGramps
from genea.config import Settings
from genea.gramps.client import (
    Conflict, GrampsClient, GrampsError, TooOld, WrongTree, open_client, tree_for,
)


@pytest.fixture
def fake():
    return FakeGramps()


@pytest.fixture
def client(tmp_path, fake):
    c = GrampsClient("https://gw.test", "me", "pw", tmp_path / "gw.json", fake.transport)
    c.login()
    return c


def test_login_pins_tree(tmp_path, fake):
    c = GrampsClient("https://gw.test", "me", "pw", tmp_path / "gw.json", fake.transport)
    assert c.login() == "tree-a"
    assert json.loads((tmp_path / "gw.json").read_text()) == {"me": "tree-a"}
    info = c.info()
    assert info["tree"] == "tree-a" and info["version"] == "3.22.0" and "EditObject" in info["permissions"]


def test_login_refuses_other_tree(tmp_path, fake):
    (tmp_path / "gw.json").write_text('{"me": "tree-b"}')
    with pytest.raises(WrongTree, match="tree-a.*tree-b|tree-b.*tree-a"):
        GrampsClient("https://gw.test", "me", "pw", tmp_path / "gw.json", fake.transport).login()
    assert ("GET", "/api/people/") not in fake.requests


def test_old_server_refused(tmp_path, fake):
    fake.version = "3.21.1"
    with pytest.raises(TooOld, match="3.22.0"):
        GrampsClient("https://gw.test", "me", "pw", tmp_path / "gw.json", fake.transport).login()


def test_bad_password_is_error(tmp_path, fake):
    with pytest.raises(GrampsError, match="403"):
        GrampsClient("https://gw.test", "me", "nope", tmp_path / "gw.json", fake.transport).login()


def test_refresh_on_401(client, fake):
    h = fake.add("people", {"gramps_id": "I1"})
    fake.fail_on[("GET", "/api/people/")] = 401
    assert client.find_by_gramps_id("people", "I1")["handle"] == h
    assert ("POST", "/api/token/refresh/") in fake.requests


def test_find_and_list_all(client, fake):
    for i in range(1203):
        fake.add("events", {"gramps_id": f"E{i}", "description": "x"})
    assert client.find_by_gramps_id("events", "E7")["gramps_id"] == "E7"
    assert client.find_by_gramps_id("events", "nope") is None
    rows = client.list_all("events", "handle,gramps_id")
    assert len(rows) == 1203 and set(rows[0]) == {"handle", "gramps_id"}


def test_put_412_is_conflict(client, fake):
    h = fake.add("events", {"description": "orig"})
    obj, etag = client.get("events", h)
    fake.objects["events"][h]["description"] = "changed"
    with pytest.raises(Conflict):
        client.update("events", h, obj, etag)


def test_put_works_when_the_server_adds_gzip_to_the_etag(client, fake):
    fake.etag_suffix = ":gzip"
    h = fake.add("events", {"description": "orig"})
    obj, etag = client.get("events", h)
    assert not etag.endswith(":gzip")
    obj["description"] = "new"
    client.update("events", h, obj, etag)
    assert fake.objects["events"][h]["description"] == "new"


def test_update_and_delete(client, fake):
    h = fake.add("events", {"description": "orig"})
    obj, etag = client.get("events", h)
    obj["description"] = "new"
    changes = client.update("events", h, obj, etag)
    assert changes[0]["type"] == "update" and fake.objects["events"][h]["description"] == "new"
    client.delete("events", h)
    assert h not in fake.objects["events"]


def test_latest_transaction_returns_transaction_id(fake, client):
    fake.seed_transaction("Remove Family", [("Family", "fOTHER")] * 3)  # transaction 1, positions 1..3
    handle = client.create("notes", {"text": {"string": "x"}})[0]["handle"]  # transaction 2, position 1
    assert client.latest_transaction("Note", handle) == 2
    assert client.transaction(2)["changes"][0]["obj_handle"] == handle


def test_latest_transaction_and_undo(client, fake):
    handle = client.create("events", {"description": "made"})[0]["handle"]
    tid = client.latest_transaction("Event", handle)
    assert tid == fake.history[-1]["id"]
    client.undo(tid)
    assert handle not in fake.objects["events"]


def test_undo_conflict_has_message(client, fake):
    handle = client.create("events", {"description": "made"})[0]["handle"]
    tid = client.latest_transaction("Event", handle)
    fake.objects["events"][handle]["description"] = "edited"
    with pytest.raises(Conflict, match="changed"):
        client.undo(tid)


def test_export(client, fake):
    fake.exports["ged"] = b"0 HEAD\n"
    assert client.export("ged") == b"0 HEAD\n"


def test_other_http_error(client, fake):
    fake.fail_on[("GET", "/api/events/")] = 500
    with pytest.raises(GrampsError, match="GET /api/events/abc: 500 injected 500"):
        client.get("events", "abc")


class _KB:
    def __init__(self, meta_dir, url):
        self.meta_dir = meta_dir
        self.settings = Settings(gramps_web_url=url, gramps_web_trees={"a.ged": "me"})


def test_http_url_refused(tmp_path, fake, monkeypatch):
    monkeypatch.setenv("GENEA_GRAMPS_PASSWORD_ME", "pw")
    with pytest.raises(GrampsError, match="https"):
        open_client(_KB(tmp_path, "http://gw.example.net"), "a.ged", fake.transport)
    open_client(_KB(tmp_path, "http://localhost:5000"), "a.ged", fake.transport)
    open_client(_KB(tmp_path, "http://v0yag3r.local:8080"), "a.ged", fake.transport)
    assert json.loads((tmp_path / "gramps_web.json").read_text()) == {"me": "tree-a"}


def test_unmapped_ged_refused():
    with pytest.raises(GrampsError, match=r"\[gramps_web_trees\]"):
        tree_for(Settings(gramps_web_trees={"a.ged": "me"}), "b.ged")


def test_login_refuses_missing_tree_claim(tmp_path, fake):
    fake.omit_tree_claim = True
    with pytest.raises(WrongTree, match="no tree claim"):
        GrampsClient("https://gw.test", "me", "pw", tmp_path / "gw.json", fake.transport).login()
    assert not (tmp_path / "gw.json").exists()
    assert ("GET", "/api/people/") not in fake.requests


def test_non_json_success_body_is_grampserror(client, fake):
    fake.html_on.add(("GET", "/api/people/"))
    with pytest.raises(GrampsError, match="not JSON"):
        client.find_by_gramps_id("people", "I1")


# --- several URLs: first one that answers wins -------------------------------------------------------------

import httpx  # noqa: E402

from genea.gramps.client import pick_url  # noqa: E402

URLS = ("http://v0yag3r.local:8080", "http://192.168.178.54:8080", "https://gw.example.ts.net")


def _only_up(fake, *up_hosts):
    """A transport on which only the given hosts answer; the others refuse the connection."""
    def handler(request):
        if request.url.host not in up_hosts:
            raise httpx.ConnectError("down", request=request)
        return fake.transport.handle_request(request)
    return httpx.MockTransport(handler)


def test_first_url_that_answers_is_used(fake):
    assert pick_url(URLS, _only_up(fake, "v0yag3r.local", "192.168.178.54")) == URLS[0]
    assert pick_url(URLS, _only_up(fake, "192.168.178.54", "gw.example.ts.net")) == URLS[1]
    assert pick_url(URLS, _only_up(fake, "gw.example.ts.net")) == URLS[2]


def test_no_url_answers_lists_them_all(fake):
    with pytest.raises(GrampsError) as e:
        pick_url(URLS, _only_up(fake))
    assert all(u in str(e.value) for u in URLS)


def test_single_url_is_not_probed(fake):
    assert pick_url(("https://gw.test",), _only_up(fake)) == "https://gw.test"


def test_private_lan_ip_may_use_http_but_public_may_not(fake):
    assert pick_url(("http://192.168.178.54:8080",), fake.transport) == "http://192.168.178.54:8080"
    for ok in ("http://10.1.2.3", "http://172.20.0.1"):
        pick_url((ok,), fake.transport)
    for bad in ("http://8.8.8.8", "http://172.32.0.1", "http://gw.example.net"):
        with pytest.raises(GrampsError, match="https"):
            pick_url((bad,), fake.transport)


def test_open_client_falls_back(tmp_path, fake, monkeypatch):
    monkeypatch.setenv("GENEA_GRAMPS_PASSWORD_ME", "pw")
    kb = _KB(tmp_path, "")
    kb.settings = Settings(gramps_web_urls=URLS, gramps_web_trees={"a.ged": "me"})
    client = open_client(kb, "a.ged", _only_up(fake, "gw.example.ts.net"))
    assert str(client._http.base_url).startswith(URLS[2])
