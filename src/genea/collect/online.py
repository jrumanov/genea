"""What the build step of `analysis collect` needs from the Pi: Gramps Web in step with the tree repo, Immich and
Perlite answering. Checked only right before proposals and links are built; the earlier steps work offline."""

from __future__ import annotations

import urllib.error
import urllib.request
from collections.abc import Callable
from types import SimpleNamespace

import httpx

from genea.analysis.apply import _exports
from genea.gramps.client import GrampsError, open_client
from genea.gramps.credentials import CredentialsMissing
from genea.gramps.snapshot import Runner, SnapshotError, matches_main, repo_of
from genea.kb import KnowledgeBase
from genea.tools.base import ToolError

Probe = Callable[[str], bool]


def default_probe(url: str) -> bool:
    """Whether something answers at the URL: any HTTP status below 400, or 401/403 (up, but wants a login)."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=10):
            return True
    except urllib.error.HTTPError as exc:
        return exc.code < 400 or exc.code in (401, 403)
    except (OSError, ValueError):
        return False


def _gramps_in_step(kb: KnowledgeBase, ged_file: str, transport: httpx.BaseTransport | None,
                    run: Runner) -> bool:
    """False when Gramps Web cannot be reached; raises when it answers with a tree that is not the repo's main."""
    path = kb.resolve_inside(ged_file).resolve()
    try:
        repo = repo_of(path, run)
    except SnapshotError as exc:
        raise ToolError(f"The tree repo cannot be checked: {exc}") from exc
    try:
        with open_client(kb, ged_file, transport) as client:
            exports = _exports(SimpleNamespace(kb=kb), client)
    except CredentialsMissing as exc:
        raise ToolError(f"Gramps Web cannot be read: {exc}") from exc
    except (GrampsError, httpx.HTTPError):
        return False
    if not matches_main(repo, path.relative_to(repo.resolve()), exports):
        raise ToolError("Gramps Web has changes that are not in main. If a genea or snapshot PR for this tree is "
                        f"open, merge it and `git pull`; otherwise run `genea snapshot {ged_file}`, merge that PR, "
                        "`git pull`; then run collect again.")
    return True


def check_online(kb: KnowledgeBase, ged_file: str, transport: httpx.BaseTransport | None, run: Runner,
                 probe: Probe = default_probe) -> None:
    """Raise ToolError naming every service that does not answer; Immich and Perlite only when configured."""
    s = kb.settings
    down = []
    if not _gramps_in_step(kb, ged_file, transport, run):
        down.append("Gramps Web")
    immich = list(dict.fromkeys(u.rstrip("/") for u in (s.immich_url, s.immich_url_remote) if u))
    if immich and s.immich_key_file and not any(probe(f"{base}/api/server/ping") for base in immich):
        down.append("Immich")
    if s.perlite_url_remote and not probe(s.perlite_url_remote):
        down.append("Perlite")
    if down:
        raise ToolError(f"Connect to the Pi ({', '.join(down)} unreachable), then run collect again.")
