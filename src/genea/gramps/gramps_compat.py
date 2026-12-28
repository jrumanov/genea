"""Load the Gramps 6 object library (`gramps.gen.lib`) without GTK.

`gramps.gen.const` imports `gi.repository.GLib` only to find the user's data, config, cache and pictures
folders. PyGObject has no wheel for Windows, so when the real `gi` cannot be imported, a minimal stand-in
for `gi.repository.GLib` is put into `sys.modules` first. Gramps is pointed at its own folder under the
temp directory (GRAMPSHOME, unless already set), so it never reads or writes config next to the repo or KB.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import sys
import tempfile
import types


def _home() -> str:
    path = os.path.join(tempfile.gettempdir(), "genea-gramps")
    os.makedirs(path, exist_ok=True)
    return path


def _install_glib_stub() -> None:
    home = _home()
    glib = types.ModuleType("gi.repository.GLib")
    glib.get_user_data_dir = lambda: home
    glib.get_user_config_dir = lambda: home
    glib.get_user_cache_dir = lambda: home
    glib.get_user_special_dir = lambda _which: None
    glib.UserDirectory = types.SimpleNamespace(DIRECTORY_PICTURES=0)
    repository = types.ModuleType("gi.repository")
    repository.GLib = glib
    gi = types.ModuleType("gi")
    gi.repository = repository
    gi.require_version = lambda *_a, **_k: None
    gi.genea_stub = True
    sys.modules.setdefault("gi", gi)
    sys.modules.setdefault("gi.repository", repository)
    sys.modules.setdefault("gi.repository.GLib", glib)


def _real_gi() -> bool:
    if "gi" in sys.modules:
        return not getattr(sys.modules["gi"], "genea_stub", False)
    try:
        return importlib.util.find_spec("gi") is not None
    except (ImportError, ValueError):
        return False


def load():
    """`gramps.gen.lib`, imported with the GLib stand-in when PyGObject is missing."""
    if "gramps.gen.lib" not in sys.modules:
        os.environ.setdefault("GRAMPSHOME", _home())
        if not _real_gi():
            _install_glib_stub()
    quiet = [logging.getLogger(name) for name in (".", ".gramps", "")]
    levels = [log.level for log in quiet]
    for log in quiet:  # no ICU/libintl warnings: genea uses no Gramps translations
        log.setLevel(logging.ERROR)
    try:
        import gramps.gen.lib as lib
    finally:
        for log, level in zip(quiet, levels):
            log.setLevel(level)

    return lib
