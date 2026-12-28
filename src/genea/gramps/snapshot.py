"""Record Gramps Web exports as a before/after snapshot PR in the tree's git repo."""

from __future__ import annotations

import gzip
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path

Runner = Callable[[list[str], Path], subprocess.CompletedProcess]


class SnapshotError(Exception):
    pass


def default_runner(args: list[str], repo: Path) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=repo, capture_output=True, text=True, encoding="utf-8", check=False)


@dataclass
class Exports:
    ged: bytes
    xml: bytes | None


def _ok(run: Runner, args: list[str], repo: Path) -> str:
    try:
        done = run(args, repo)
    except OSError as e:
        raise SnapshotError(f"cannot run {args[0]}: {e}") from e
    if done.returncode != 0:
        raise SnapshotError(f"`{' '.join(args)}` failed: {(done.stderr or done.stdout).strip()}")
    return done.stdout


def repo_of(ged_path: Path, run: Runner = default_runner) -> Path:
    folder = Path(ged_path).resolve().parent
    try:
        done = run(["git", "rev-parse", "--show-toplevel"], folder)
    except OSError as e:
        raise SnapshotError(f"cannot run git: {e}") from e
    if done.returncode != 0:
        raise SnapshotError(f"{folder} is not inside a git repository")
    return Path(done.stdout.strip())


# offline collect must not sit on a credential prompt or a stalled connection
_NO_WAIT = ["-c", "credential.interactive=never", "-c", "core.askPass=", "-c", "http.lowSpeedLimit=1000",
            "-c", "http.lowSpeedTime=20"]


def pull_main(ged_path: Path, run: Runner = default_runner) -> str | None:
    """`git pull --ff-only` in the tree's repo when it is on a clean main; None when that worked, else a warning.

    Never raises: collect goes on with the file as it is on disk.
    """
    try:
        repo = repo_of(ged_path, run)
    except SnapshotError as exc:
        return f"could not pull ({exc}); using the local copy"

    def reason() -> str | None:
        try:
            if _ok(run, ["git", "branch", "--show-current"], repo).strip() != "main":
                return "the tree repo is not on main"
            if _ok(run, ["git", "status", "--porcelain"], repo).strip():
                return "the tree repo has uncommitted changes"
            _ok(run, ["git", *_NO_WAIT, "pull", "--ff-only"], repo)
        except SnapshotError as exc:
            return (str(exc).splitlines() or ["git pull failed"])[0]
        return None

    why = reason()
    if why is None:
        return None
    try:
        head = _ok(run, ["git", "rev-parse", "--short", "HEAD"], repo).strip()
    except SnapshotError:
        return f"could not pull ({why}); using the local copy"
    return f"could not pull ({why}); using the local copy as of {head}"


def check_repo(repo: Path, run: Runner = default_runner) -> None:
    if _ok(run, ["git", "branch", "--show-current"], repo).strip() != "main":
        raise SnapshotError("the tree repo is not on main: run `git checkout main`")
    if _ok(run, ["git", "status", "--porcelain"], repo).strip():
        raise SnapshotError("the tree repo is not clean: commit or stash your changes first")
    _ok(run, ["git", "fetch", "origin"], repo)
    if _ok(run, ["git", "rev-list", "--count", "main..origin/main"], repo).strip() != "0":
        raise SnapshotError("main is behind origin/main: run `git pull` first")
    try:
        done = run(["gh", "--version"], repo)
    except OSError:
        done = None
    if done is None or done.returncode != 0:
        raise SnapshotError("the GitHub CLI `gh` is not available: install it and run `gh auth login`")


def same_tree(a: bytes, b: bytes) -> bool:
    """Equal after dropping the 0 HEAD record (it carries export dates).

    Lines are compared as raw bytes, so a line-ending-only or trailing-newline difference
    counts as a difference, so the diff stays honest.
    """

    def records(data: bytes) -> list[bytes]:
        kept, skipping = [], False
        for line in data.splitlines(keepends=True):
            if line.startswith(b"0 "):
                skipping = line.strip() == b"0 HEAD"
            if not skipping:
                kept.append(line)
        return kept

    return records(a) == records(b)


def same_tree_any_eol(a: bytes, b: bytes) -> bool:
    """same_tree, but CRLF and LF count as equal.

    For "did Gramps Web change?": a work tree with core.autocrlf=true holds CRLF while Gramps exports
    LF, and git converts back on commit, so the difference is not a change.
    """
    return same_tree(a.replace(b"\r\n", b"\n"), b.replace(b"\r\n", b"\n"))


def same_xml(a: bytes, b: bytes) -> bool:
    """Equal after gunzip and without the export date.

    The gzip header carries the export time, and the XML header's <created date="..."/> carries the
    export day, so neither is a change of the tree. The Gramps version attribute still counts.
    """

    def plain(data: bytes) -> bytes:
        try:
            data = gzip.decompress(data)
        except (OSError, EOFError):
            pass
        return re.sub(rb'(<created\s+date=")[^"]*(")', rb"\1\2", data, count=1)

    return plain(a) == plain(b)


def keep_main_head(main: bytes, new: bytes) -> bytes:
    """`new` with its 0 HEAD record replaced by main's, in the line ending `new` uses.

    Everything outside the HEAD record stays byte-identical; `new` is returned as it is when main has none.
    """

    def split(data: bytes) -> tuple[list[bytes], list[bytes], list[bytes]] | None:
        lines = data.splitlines(keepends=True)
        start = next((i for i, x in enumerate(lines) if x.strip() == b"0 HEAD"), None)
        if start is None:
            return None
        end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith(b"0 ")), len(lines))
        return lines[:start], lines[start:end], lines[end:]

    old, fresh = split(main), split(new)
    if old is None or fresh is None:
        return new
    eol = b"\r\n" if b"\r\n" in new else b"\n"
    head = [x.rstrip(b"\r\n") + eol for x in old[1]]
    return b"".join(fresh[0] + head + fresh[2])


def matches_main(repo: Path, ged_rel: Path, now: Exports) -> bool:
    """Whether the Gramps Web export holds the tree main already has (HEAD record, line endings and gzip dates aside)."""
    ged_path = repo / ged_rel
    if not ged_path.exists() or not same_tree_any_eol(now.ged, ged_path.read_bytes()):
        return False
    if now.xml is None:
        return True
    xml_path = repo / ged_rel.with_suffix(".gramps")
    return xml_path.exists() and same_xml(xml_path.read_bytes(), now.xml)


def _today() -> str:
    return date.today().isoformat()


def _taken(run: Runner, repo: Path, branch: str) -> bool:
    if run(["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], repo).returncode == 0:
        return True
    return bool(_ok(run, ["git", "ls-remote", "--heads", "origin", branch], repo).strip())


def _write(repo: Path, ged_rel: Path, exports: Exports, written: list[str]) -> None:
    (repo / ged_rel).write_bytes(exports.ged)
    written.append(ged_rel.as_posix())
    if exports.xml is not None:
        xml_rel = ged_rel.with_suffix(".gramps")
        (repo / xml_rel).write_bytes(exports.xml)
        written.append(xml_rel.as_posix())


def _commit(run: Runner, repo: Path, message: str) -> None:
    _ok(run, ["git", "add", "-A"], repo)
    _ok(run, ["git", "commit", "-m", message], repo)


def open_pr(
    repo: Path,
    ged_rel: Path,
    analysis: str,
    after: Exports,
    body: str,
    title: str,
    run: Runner = default_runner,
) -> str:
    today = _today()
    base = f"genea/{today}-{analysis}"
    branch, n = base, 1
    while _taken(run, repo, branch):
        n += 1
        branch = f"{base}-{n}"
    _ok(run, ["git", "checkout", "-b", branch], repo)
    written: list[str] = []
    try:
        _write(repo, ged_rel, after, written)
        _commit(run, repo, title)
        _ok(run, ["git", "push", "-u", "origin", branch], repo)
        out = _ok(
            run,
            [
                "gh", "pr", "create", "--base", "main", "--head", branch,
                "--title", title, "--body", body,
            ],
            repo,
        )
        _ok(run, ["git", "checkout", "main"], repo)
    except Exception as e:
        back = run(["git", "checkout", "-f", "main"], repo)
        # files written by this call that never got committed would make the next check_repo fail
        run(["git", "clean", "-f", "--", *written], repo)
        left = "" if back.returncode == 0 else " (could not switch back to main: run `git checkout -f main`)"
        raise SnapshotError(f"snapshot failed on branch {branch}, kept for you to finish by hand{left}: {e}") from e
    return out.strip().splitlines()[-1]
