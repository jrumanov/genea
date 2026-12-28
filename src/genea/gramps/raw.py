"""Turn genea's object dicts into the raw Gramps 6 JSON that POST /api/transactions/ accepts.

The object endpoints of Gramps Web read and write a simplified form (types as strings such as "Baptism", no
`_class` on nested objects, computed keys such as `Date.year`). The transactions endpoint does not: it builds
each `new` straight from the raw form (`gramps_object_from_dict`), and without `force` compares each `old` with
`object_to_dict` of the stored object (`diff_items`). So every object is first normalized the way Gramps Web's
`fix_object_dict` does, then instantiated as a real `gramps.gen.lib` object and serialized with Gramps' own
`object_to_dict`.
"""

from __future__ import annotations

import copy
from functools import lru_cache
from typing import Any

from genea.gramps import gramps_compat

lib = gramps_compat.load()
from gramps.gen.lib.json_utils import data_to_object, object_to_dict  # noqa: E402

TYPE_KEYS = ("type", "place_type", "media_type", "frel", "mrel")
# nested objects that the simplified form writes without `_class`: (parent class or None, key) -> class
_NESTED = {
    "date": "Date", "media_list": "MediaRef", "child_ref_list": "ChildRef", "event_ref_list": "EventRef",
    "address_list": "Address", "urls": "Url", "lds_ord_list": "LdsOrd", "person_ref_list": "PersonRef",
    "surname_list": "Surname", "text": "StyledText", "alt_loc": "Location", "reporef_list": "RepoRef",
    "placeref_list": "PlaceRef", "tags": "StyledTextTag", "alt_names": "PlaceName", "primary_name": "Name",
    "alternate_names": "Name",
}


class RawError(ValueError):
    """An object dict that cannot be turned into a Gramps object."""


def _gramps_class(name: Any):
    cls = getattr(lib, name, None) if isinstance(name, str) else None
    return cls if isinstance(cls, type) else None


@lru_cache(maxsize=None)
def _empty(class_name: str) -> dict:
    return object_to_dict(_gramps_class(class_name)())


def _nested_class(parent: str, key: str) -> str:
    if key == "name" and parent == "Place":
        return "PlaceName"
    if key == "attribute_list":
        return "SrcAttribute" if parent in ("Citation", "Source") else "Attribute"
    if key in _NESTED:
        return _NESTED[key]
    raise RawError(f"no Gramps class for {parent}.{key}")


def _type_class(parent: str, key: str) -> str | None:
    if key == "role":
        return "EventRoleType"
    if key == "origintype":
        return "NameOriginType"
    if key == "name" and parent == "StyledTextTag":
        return "StyledTextTagType"
    if key in TYPE_KEYS:
        name = {"Family": "FamilyRelType", "RepoRef": "SourceMediaType"}.get(parent, f"{parent}Type")
        return name if _gramps_class(name) else None
    return None


def _type_dict(class_name: str, value: str) -> dict:
    """A GrampsType from its XML string or, failing that, its English display string (like Gramps Web)."""
    obj = _gramps_class(class_name)()
    obj.set_from_xml_str(value)
    if obj.is_custom() and value not in obj._E2IMAP:
        obj.set(value)
    return object_to_dict(obj)


def _normalize(data: dict, class_name: str) -> dict:
    if _gramps_class(class_name) is None:
        raise RawError(f"{class_name} is not a Gramps class")
    keys = _empty(class_name).keys()
    out: dict[str, Any] = {"_class": class_name}
    for key, value in data.items():
        if key == "_class" or key not in keys:  # computed (Date.year) or extra keys (profile, backlinks)
            continue
        type_class = _type_class(class_name, key)
        if type_class and isinstance(value, str):
            out[key] = _type_dict(type_class, value)
        elif type_class and isinstance(value, dict):
            out[key] = _normalize(value, value.get("_class") or type_class)
        elif key in ("rect", "mother_handle", "father_handle", "famc") and not value:
            out[key] = None
        elif key == "date" and value is None:
            out[key] = copy.deepcopy(_empty("Date"))
        elif isinstance(value, dict):
            out[key] = _normalize(value, value.get("_class") or _nested_class(class_name, key))
        elif isinstance(value, list):
            out[key] = [_normalize(v, v.get("_class") or _nested_class(class_name, key)) if isinstance(v, dict)
                        else v for v in value]
        else:
            out[key] = value
    return out


def _complete(data: dict) -> dict:
    """Missing keys filled in from an empty object of the class, like Gramps Web's complete_gramps_object_dict."""
    for key, value in data.items():
        if isinstance(value, dict):
            data[key] = _complete(value)
        elif isinstance(value, list):
            data[key] = [_complete(v) if isinstance(v, dict) else v for v in value]
    for key, value in _empty(data["_class"]).items():
        data.setdefault(key, copy.deepcopy(value))
    return data


def _recalc_dates(data: Any) -> None:
    if isinstance(data, dict):
        if data.get("_class") == "Date":
            date = data_to_object(data)
            date.recalc_sort_value()
            data["sortval"] = date.sortval
        else:
            for value in data.values():
                _recalc_dates(value)
    elif isinstance(data, list):
        for value in data:
            _recalc_dates(value)


def to_object(data: dict, class_name: str | None = None):
    """The real Gramps object for a simplified or raw object dict."""
    class_name = class_name or data.get("_class")
    if not class_name:
        raise RawError("the object has no _class")
    normalized = _complete(_normalize(copy.deepcopy(data), class_name))
    _recalc_dates(normalized)
    try:
        return data_to_object(normalized)
    except (TypeError, ValueError, KeyError, AttributeError) as exc:
        raise RawError(f"{class_name} {data.get('handle') or ''}: {exc}") from exc


def to_raw(data: dict, class_name: str | None = None) -> dict:
    """The raw Gramps 6 JSON of an object dict, exactly as Gramps' own object_to_dict writes it."""
    return object_to_dict(to_object(data, class_name))
