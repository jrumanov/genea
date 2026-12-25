"""An in-memory stand-in for the Gramps Web API, served through httpx.MockTransport."""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import re
import uuid

import httpx

from genea.gramps import gramps_compat

_lib = gramps_compat.load()
from gramps.gen.lib.json_utils import data_to_object, object_to_dict  # noqa: E402
from gramps.gen.merge.diff import diff_items  # noqa: E402

from genea.gramps.raw import to_raw  # noqa: E402

KINDS = {"people": "Person", "families": "Family", "events": "Event", "notes": "Note",
         "citations": "Citation", "places": "Place", "sources": "Source"}
CLASS_TO_KIND = {v: k for k, v in KINDS.items()}


def _complete(data: dict) -> dict:
    """gramps-webapi 3.26.0 api/util.py complete_gramps_object_dict: no fix_object_dict, so strings stay strings."""
    for key, value in data.items():
        if isinstance(value, list):
            data[key] = [_complete(v) if isinstance(v, dict) else v for v in value]
        elif isinstance(value, dict):
            data[key] = _complete(value)
    cls = data.get("_class")
    if cls is None:
        return data
    for key, value in object_to_dict(_lib.__dict__[cls]()).items():
        data.setdefault(key, value)
    return data


def _raw_object(new: dict):
    """What apply_transactions does with `new` (gramps_object_from_dict); raises on the simplified form."""
    obj = data_to_object(_complete(copy.deepcopy(new)))
    _check_types(obj)
    return obj


def _check_types(obj) -> None:
    """A plain string where Gramps keeps a GrampsType breaks the commit on the real server (a 500)."""
    for key, value in getattr(obj, "__dict__", {}).items():
        if key.lstrip("_").split("__")[-1] in ("type", "role", "frel", "mrel", "place_type", "media_type",
                                               "origintype") and isinstance(value, str):
            raise TypeError(f"{type(obj).__name__}.{key} is the string {value!r}, not a Gramps type")
        for item in value if isinstance(value, list) else [value]:
            if hasattr(item, "__dict__") and not isinstance(item, (str, int, float)):
                _check_types(item)


def _simplify(data):
    """The simplified form the object endpoints return: Gramps types as their XML strings."""
    if isinstance(data, list):
        return [_simplify(v) for v in data]
    if not isinstance(data, dict):
        return data
    if isinstance(_lib.__dict__.get(data.get("_class") or ""), type) and issubclass(
            _lib.__dict__[data["_class"]], _lib.GrampsType):
        return data_to_object(data).xml_str()
    return {k: _simplify(v) for k, v in data.items()}


def _b64(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")


def etag_of(obj: dict) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


class FakeGramps:
    def __init__(self):
        self.tree = "tree-a"
        self.omit_tree_claim = False
        self.html_on: set[tuple[str, str]] = set()  # (method, path prefix) -> 200 with an HTML body
        self.empty_post_response = False  # POST answers 201 with []
        self.version = "3.22.0"
        self.etag_suffix = ""  # ":gzip" like a compressing server adds to the ETag of a GET
        self.permissions = ["ViewPrivate", "AddObject", "EditObject", "DeleteObject"]
        self.objects: dict[str, dict[str, dict]] = {k: {} for k in KINDS}
        self.history: list[dict] = []  # transactions: {id, description, changes: [change rows]}
        self.undone: list[int] = []
        self.exports: dict[str, bytes] = {}
        self.fail_on: dict[tuple[str, str], int] = {}  # (method, path prefix) -> status, returned once
        self.requests: list[tuple[str, str]] = []
        self.posted: list[list[dict]] = []  # raw payloads of POST /api/transactions/, as sent
        self._tokens = 0
        self.transport = httpx.MockTransport(self._handle)

    def add(self, kind: str, obj: dict) -> str:
        handle = obj.get("handle") or uuid.uuid4().hex
        self.objects[kind][handle] = {**obj, "handle": handle}
        return handle

    def _record(self, kind: str, handle: str, old: dict | None, new: dict | None) -> int:
        tid = len(self.history) + 1
        change = {"id": 1, "obj_class": KINDS[kind], "obj_handle": handle, "trans_type": "update",
                  "transaction_id": tid, "kind": kind, "old": copy.deepcopy(old), "new": copy.deepcopy(new)}
        self.history.append({"id": tid, "description": f"Edit {KINDS[kind]}", "changes": [change]})
        return tid

    def seed_transaction(self, description: str, changes: list[tuple[str, str]]) -> int:
        """An unrelated transaction of (class, handle) changes; the objects are not touched."""
        tid = len(self.history) + 1
        rows = [{"id": n, "obj_class": c, "obj_handle": h, "trans_type": "update", "transaction_id": tid,
                 "kind": None, "old": None, "new": None} for n, (c, h) in enumerate(changes, 1)]
        self.history.append({"id": tid, "description": description, "changes": rows})
        return tid

    def _token(self) -> str:
        self._tokens += 1
        claims = {"tree": self.tree, "permissions": self.permissions, "n": self._tokens}
        if self.omit_tree_claim:
            del claims["tree"]
        return f"{_b64({'alg': 'none'})}.{_b64(claims)}.sig"

    @staticmethod
    def _json(status: int, body, headers: dict | None = None) -> httpx.Response:
        return httpx.Response(status, json=body, headers=headers)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        resp = self._dispatch(request)
        if resp.status_code < 400 and any(request.method == m and request.url.path.startswith(p)
                                          for m, p in self.html_on):  # applied, but the body is not JSON
            return httpx.Response(resp.status_code, text="<html>proxy</html>", headers={"content-type": "text/html"})
        return resp

    def _dispatch(self, request: httpx.Request) -> httpx.Response:
        method, path = request.method, request.url.path
        self.requests.append((method, path))
        for (m, prefix), status in list(self.fail_on.items()):
            if m == method and path.startswith(prefix):
                del self.fail_on[(m, prefix)]
                return self._json(status, {"error": {"message": f"injected {status}"}})
        if path == "/api/token/":
            body = json.loads(request.content)
            if not body.get("username") or body.get("password") != "pw":
                return self._json(403, {"error": {"message": "Invalid credentials"}})
            return self._json(200, {"access_token": self._token(), "refresh_token": "refresh-1"})
        if path == "/api/token/refresh/":
            return self._json(200, {"access_token": self._token()})
        if not request.headers.get("authorization", "").startswith("Bearer "):
            return self._json(401, {"error": {"message": "Unauthorized"}})
        if path == "/api/metadata/":
            return self._json(200, {"gramps_webapi": {"version": self.version}})
        if m := re.fullmatch(r"/api/exporters/(\w+)/file", path):
            data = self.exports.get(m.group(1))
            if data is None:
                return self._json(404, {"error": {"message": "no such exporter"}})
            return httpx.Response(200, content=data)
        if path == "/api/transactions/" and method == "POST":
            return self._transaction(json.loads(request.content))
        if m := re.fullmatch(r"/api/transactions/history/objects/(\w+)/(\w+)", path):
            rows = [c for t in self.history for c in t["changes"]
                    if c["obj_class"] == m.group(1) and c["obj_handle"] == m.group(2)]
            rows.sort(key=lambda c: -c["transaction_id"])
            size = int(request.url.params.get("pagesize", len(rows) or 1))
            keys = ("id", "obj_class", "obj_handle", "trans_type", "transaction_id")
            return self._json(200, [{k: c[k] for k in keys} for c in rows[:size]])
        if m := re.fullmatch(r"/api/transactions/history/(\d+)", path):
            t = next((x for x in self.history if x["id"] == int(m.group(1))), None)
            if t is None:
                return self._json(404, {"error": {"message": "Transaction not found"}})
            keys = ("id", "obj_class", "obj_handle", "trans_type", "transaction_id")
            return self._json(200, {"id": t["id"], "description": t["description"],
                                    "changes": [{k: c[k] for k in keys} for c in t["changes"]]})
        if m := re.fullmatch(r"/api/transactions/history/(\d+)/undo", path):
            return self._undo(int(m.group(1)))
        if (m := re.fullmatch(r"/api/(\w+)/", path)) and m.group(1) in KINDS:
            return self._collection(request, m.group(1))
        if (m := re.fullmatch(r"/api/(\w+)/(\w+)", path)) and m.group(1) in KINDS:
            return self._item(request, m.group(1), m.group(2))
        return self._json(404, {"error": {"message": "not found"}})

    def _collection(self, request: httpx.Request, kind: str) -> httpx.Response:
        if request.method == "POST":
            obj = json.loads(request.content)
            if not obj.get("gramps_id"):  # Gramps Web assigns the next id, like Gramps itself
                obj["gramps_id"] = f"{KINDS[kind][0]}{len(self.objects[kind]) + 1000:04d}"
            if kind == "places" and "profile" not in obj:  # Gramps Web derives the profile from the name
                obj["profile"] = {"name": (obj.get("name") or {}).get("value") or obj.get("title", "")}
            handle = self.add(kind, obj)
            tid = self._record(kind, handle, None, self.objects[kind][handle])
            if self.empty_post_response:
                return self._json(201, [])
            return self._json(201, [{"type": "add", "handle": handle, "_class": KINDS[kind], "trans_id": tid}])
        params = request.url.params
        items = list(self.objects[kind].values())
        if "gramps_id" in params:
            items = [o for o in items if o.get("gramps_id") == params["gramps_id"]]
        size = int(params.get("pagesize", 0)) or len(items) or 1
        page = int(params.get("page", 1))
        items = items[(page - 1) * size:page * size]
        if "profile" not in params:  # like Gramps Web: the profile only when asked for, even if in `keys`
            items = [{k: v for k, v in o.items() if k != "profile"} for o in items]
        if "keys" in params:
            keys = params["keys"].split(",")
            items = [{k: o[k] for k in keys if k in o} for o in items]
        return self._json(200, items)

    def _item(self, request: httpx.Request, kind: str, handle: str) -> httpx.Response:
        current = self.objects[kind].get(handle)
        if current is None:
            return self._json(404, {"error": {"message": "Object not found"}})
        if request.method == "GET":
            body = current if "profile" in request.url.params else {k: v for k, v in current.items() if k != "profile"}
            return self._json(200, body, {"ETag": f'"{etag_of(current)}{self.etag_suffix}"'})
        if request.method == "PUT":
            if request.headers.get("if-match", "").strip('"') != etag_of(current):
                return self._json(412, {"error": {"message": "Precondition failed"}})
            new = {**json.loads(request.content), "handle": handle}
            self.objects[kind][handle] = new
            tid = self._record(kind, handle, current, new)
            return self._json(200, [{"type": "update", "handle": handle, "_class": KINDS[kind], "trans_id": tid}])
        if request.method == "DELETE":
            del self.objects[kind][handle]
            tid = self._record(kind, handle, current, None)
            return self._json(200, [{"type": "delete", "handle": handle, "_class": KINDS[kind], "trans_id": tid}])
        return self._json(405, {"error": {"message": "method not allowed"}})

    def _transaction(self, changes: list[dict]) -> httpx.Response:
        """One POST /api/transactions/ like gramps-webapi 3.26.0 without `force`: `old` must equal the stored
        object in raw form (diff_items), `new` must be raw Gramps JSON; otherwise nothing is written."""
        self.posted.append(copy.deepcopy(changes))
        tid = len(self.history) + 1
        rows = []
        for n, c in enumerate(changes, 1):
            kind, handle = CLASS_TO_KIND[c["_class"]], c["handle"]
            old = self.objects[kind].get(handle)
            if c["type"] == "update" and old is None:
                return self._json(404, {"error": {"message": f"{c['_class']} {handle} not found"}})
            try:
                if bool(c["old"]) if old is None else diff_items(c["_class"], c["old"] or {}, to_raw(old, c["_class"])):
                    return self._json(400, {"error": {"message": "Object has changed"}})
            except (KeyError, TypeError):
                return self._json(400, {"error": {"message": "Error while processing transaction"}})
            try:
                _raw_object(c["new"])
            except Exception as exc:  # noqa: BLE001 - the real server answers any failure here with a 500
                return self._json(500, {"error": {"message": f"Internal server error ({exc})"}})
            rows.append({"id": n, "obj_class": c["_class"], "obj_handle": handle, "trans_type": c["type"],
                         "transaction_id": tid, "kind": kind, "old": copy.deepcopy(old),
                         "new": _simplify(c["new"])})
        for row in rows:
            self.objects[row["kind"]][row["obj_handle"]] = copy.deepcopy(row["new"])
        self.history.append({"id": tid, "description": "Genea transaction", "changes": rows})
        return self._json(200, [{"type": c["type"], "handle": c["handle"], "_class": c["_class"]} for c in changes])

    def _undo(self, tid: int) -> httpx.Response:
        t = next((x for x in self.history if x["id"] == tid), None)
        if t is None:
            return self._json(404, {"error": {"message": "Transaction not found"}})
        real = [c for c in t["changes"] if c["kind"]]
        for c in real:
            if self.objects[c["kind"]].get(c["obj_handle"]) != c["new"]:
                return self._json(409, {"error": {"message": "Object changed since the transaction"}})
        self.undone.append(tid)
        for c in reversed(real):
            kind, handle, current = c["kind"], c["obj_handle"], self.objects[c["kind"]].get(c["obj_handle"])
            if c["old"] is None:
                del self.objects[kind][handle]
            else:
                self.objects[kind][handle] = c["old"]
            self._record(kind, handle, current, c["old"])
        return self._json(200, [])
