"""Gramps Web HTTP client: one user, one tree, ETag-guarded writes. Tokens live in memory only."""

from __future__ import annotations

import base64
import ipaddress
import json
import logging
from pathlib import Path
from urllib.parse import urlparse

import httpx

from genea.config import Settings
from genea.gramps.credentials import get_password

MIN_API_VERSION = (3, 22, 0)
PAGE_SIZE = 500
ENCODING_SUFFIXES = (":gzip", ":br", ":zstd", ":deflate")  # a compressing server adds one to the ETag of a GET
TIMEOUT = 30.0
ID_PREFIXES = {"events": "E", "citations": "C", "notes": "N", "places": "P"}
PROBE_TIMEOUT = 3.0  # seconds to wait for a URL to answer before the next one is tried
log = logging.getLogger(__name__)


class GrampsError(Exception):
    """A Gramps Web request failed or was refused."""


class Conflict(GrampsError):
    """The object changed on the server (HTTP 412), or an undo no longer applies."""


class TooOld(GrampsError):
    """The server's API is older than MIN_API_VERSION."""


class WrongTree(GrampsError):
    """The login reached a different tree than the one pinned for this user."""


def tree_for(settings: Settings, ged_file: str) -> str:
    """The Gramps Web user mapped to a KB-relative .ged."""
    user = settings.gramps_web_trees.get(ged_file)
    if not user:
        raise GrampsError(
            f"{ged_file} is not mapped to a Gramps Web tree; add it under [gramps_web_trees] "
            f"in the KB config"
        )
    return user


def _claims(token: str) -> dict:
    try:
        payload = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError) as e:
        raise GrampsError("Gramps Web returned an access token that cannot be read") from e


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(p) for p in text.split(".")[:3] if p.isdigit())


def _plain_etag(header: str) -> str:
    """The ETag of the object itself. A compressed response (flask-compress) carries `"<hash>:gzip"`, but the server
    checks If-Match against `<hash>`, so sending the suffix back makes every PUT fail with 412."""
    etag = header.strip()
    if etag.startswith("W/"):
        etag = etag[2:]
    etag = etag.strip('"')
    for suffix in ENCODING_SUFFIXES:
        if etag.endswith(suffix):
            return etag[: -len(suffix)]
    return etag


class GrampsClient:
    def __init__(self, url: str, user: str, password: str, state_file: Path,
                 transport: httpx.BaseTransport | None = None):
        self.user = user
        self._password = password
        self.state_file = state_file
        self._http = httpx.Client(base_url=url.rstrip("/"), transport=transport, timeout=TIMEOUT)
        self._access = ""
        self._refresh = ""
        self._claims: dict = {}
        self._version = ""

    def __enter__(self) -> GrampsClient:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def _send(self, method: str, path: str, *, auth: bool = True, retry: bool = True, **kw) -> httpx.Response:
        headers = dict(kw.pop("headers", {}))
        if auth and self._access:
            headers["Authorization"] = f"Bearer {self._access}"
        try:
            resp = self._http.request(method, path, headers=headers, **kw)
        except httpx.HTTPError as e:
            raise GrampsError(f"{method} {path}: {type(e).__name__}") from e
        if resp.status_code == 401 and auth and retry and self._refresh:
            self._do_refresh()
            headers.pop("Authorization", None)
            return self._send(method, path, retry=False, headers=headers, **kw)
        return resp

    def _do_refresh(self) -> None:
        path = "/api/token/refresh/"
        resp = self._send("POST", path, auth=False, retry=False,
                          headers={"Authorization": f"Bearer {self._refresh}"})
        self._check(resp, "POST", path)
        self._access = self._json(resp, "POST", path)["access_token"]

    @staticmethod
    def _message(resp: httpx.Response) -> str:
        try:
            return str(resp.json()["error"]["message"])
        except (ValueError, KeyError, TypeError):
            return resp.reason_phrase or ""

    def _check(self, resp: httpx.Response, method: str, path: str) -> httpx.Response:
        if resp.status_code >= 400:
            raise GrampsError(f"{method} {path}: {resp.status_code} {self._message(resp)}")
        return resp

    @staticmethod
    def _json(resp: httpx.Response, method: str, path: str):
        try:
            return resp.json()
        except ValueError as e:
            raise GrampsError(f"{method} {path}: the response is not JSON") from e

    def _call(self, method: str, path: str, **kw) -> httpx.Response:
        return self._check(self._send(method, path, **kw), method, path)

    def _call_json(self, method: str, path: str, **kw):
        return self._json(self._call(method, path, **kw), method, path)

    def login(self) -> str:
        path = "/api/token/"
        resp = self._send("POST", path, auth=False,
                          json={"username": self.user, "password": self._password})
        body = self._json(self._check(resp, "POST", path), "POST", path)
        self._access, self._refresh = body["access_token"], body.get("refresh_token", "")
        self._claims = _claims(self._access)
        tree = str(self._claims.get("tree") or "")
        if not tree:
            raise WrongTree("Gramps Web returned no tree claim; refusing to write")
        meta = self._call_json("GET", "/api/metadata/")
        self._version = str(meta.get("gramps_webapi", {}).get("version", ""))
        if _version(self._version) < MIN_API_VERSION:
            need = ".".join(map(str, MIN_API_VERSION))
            raise TooOld(f"Gramps Web API {self._version or 'unknown'} is too old: need {need} or newer")
        self._pin(tree)
        return tree

    def _pin(self, tree: str) -> None:
        pinned = {}
        if self.state_file.exists():
            pinned = json.loads(self.state_file.read_text(encoding="utf-8"))
        if self.user in pinned:
            if pinned[self.user] != tree:
                raise WrongTree(
                    f"User '{self.user}' reached tree {tree}, but it is pinned to {pinned[self.user]}"
                )
            return
        pinned[self.user] = tree
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(pinned), encoding="utf-8")

    def info(self) -> dict:
        return {"tree": self._claims.get("tree", ""), "version": self._version,
                "permissions": list(self._claims.get("permissions", []))}

    def get(self, kind: str, handle: str, profile: bool = False) -> tuple[dict, str]:
        """The object and its ETag; Gramps Web adds the `profile` (display names, dates) only when asked."""
        resp = self._call("GET", f"/api/{kind}/{handle}", params={"profile": "self"} if profile else None)
        return self._json(resp, "GET", f"/api/{kind}/{handle}"), _plain_etag(resp.headers.get("ETag", ""))

    def find_by_gramps_id(self, kind: str, gramps_id: str) -> dict | None:
        rows = self._call_json("GET", f"/api/{kind}/", params={"gramps_id": gramps_id, "profile": "self"})
        return rows[0] if rows else None

    def list_all(self, kind: str, keys: str) -> list[dict]:
        out: list[dict] = []
        page = 1
        while True:
            rows = self._call_json("GET", f"/api/{kind}/",
                                   params={"keys": keys, "page": page, "pagesize": PAGE_SIZE,
                                           **({"profile": "self"} if "profile" in keys.split(",") else {})})
            out.extend(rows)
            if len(rows) < PAGE_SIZE:
                return out
            page += 1

    def create(self, kind: str, obj: dict) -> list[dict]:
        return self._call_json("POST", f"/api/{kind}/", json=obj)

    def update(self, kind: str, handle: str, obj: dict, etag: str) -> list[dict]:
        path = f"/api/{kind}/{handle}"
        resp = self._send("PUT", path, json=obj, headers={"If-Match": f'"{etag}"'})
        if resp.status_code == 412:
            raise Conflict(f"PUT {path}: the object changed on the server")
        return self._json(self._check(resp, "PUT", path), "PUT", path)

    def delete(self, kind: str, handle: str) -> None:
        self._call("DELETE", f"/api/{kind}/{handle}")

    def post_transaction(self, changes: list[dict]) -> list[dict]:
        """Write every change in one request, so Gramps Web stores them as one transaction."""
        return self._call_json("POST", "/api/transactions/", json=changes)

    def next_gramps_ids(self, kind: str, count: int) -> list[str]:
        """The next `count` free Gramps ids of events, citations, notes or places, after the highest one."""
        prefix = ID_PREFIXES[kind]
        top = 0
        for row in self.list_all(kind, "gramps_id"):
            gid = row.get("gramps_id") or ""
            if gid.startswith(prefix) and gid[len(prefix):].isdigit():
                top = max(top, int(gid[len(prefix):]))
        return [f"{prefix}{n:04d}" for n in range(top + 1, top + 1 + count)]

    def latest_transaction(self, obj_class: str, handle: str) -> int:
        rows = self._call_json("GET", f"/api/transactions/history/objects/{obj_class}/{handle}",
                               params={"sort": "-id", "pagesize": 1})
        if not rows:
            raise GrampsError(f"No transaction found for {obj_class} {handle}")
        return rows[0]["transaction_id"]

    def transaction(self, transaction_id: int) -> dict:
        return self._call_json("GET", f"/api/transactions/history/{transaction_id}")

    def undo(self, transaction_id: int) -> None:
        path = f"/api/transactions/history/{transaction_id}/undo"
        resp = self._send("POST", path)
        if resp.status_code in (409, 412, 422):
            raise Conflict(f"POST {path}: {resp.status_code} {self._message(resp)}")
        self._check(resp, "POST", path)

    def export(self, extension: str) -> bytes:
        return self._call("GET", f"/api/exporters/{extension}/file").content


def _is_private_ip(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False


def _check_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme == "https" and parsed.hostname:
        return
    host = parsed.hostname or ""
    if parsed.scheme == "http" and (host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local")
                                    or _is_private_ip(host)):
        return
    raise GrampsError(
        f"gramps_web_url must be an https:// URL (http:// only for localhost, a .local name or a private LAN "
        f"address), got '{url}'")


def urls_of(settings: Settings) -> tuple[str, ...]:
    urls = settings.gramps_web_urls or ((settings.gramps_web_url,) if settings.gramps_web_url else ())
    if not urls:
        raise GrampsError("gramps_web_url (or gramps_web_urls) is not set in the KB config")
    return urls


def pick_url(urls: tuple[str, ...], transport: httpx.BaseTransport | None = None) -> str:
    """The first URL that answers. One URL is returned as it is, without a request. Any HTTP answer counts."""
    for url in urls:
        _check_url(url)
    if len(urls) == 1:
        return urls[0]
    for url in urls:
        try:
            with httpx.Client(base_url=url.rstrip("/"), transport=transport, timeout=PROBE_TIMEOUT) as probe:
                probe.get("/api/metadata/")
        except httpx.HTTPError as e:
            log.info("Gramps Web not reachable at %s (%s)", url, type(e).__name__)
            continue
        log.info("Gramps Web: using %s", url)
        return url
    raise GrampsError("Gramps Web is not reachable at any of: " + ", ".join(urls))


def open_client(kb, ged_file: str, transport: httpx.BaseTransport | None = None) -> GrampsClient:
    """Log in with the user mapped to ged_file; the caller closes the client."""
    url = pick_url(urls_of(kb.settings), transport)
    user = tree_for(kb.settings, ged_file)
    client = GrampsClient(url, user, get_password(user), kb.meta_dir / "gramps_web.json", transport)
    client.login()
    return client
