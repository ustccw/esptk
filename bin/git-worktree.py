#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# chenwu@espressif.com
"""
Remove linked git worktrees by branch name, path, or a numbered list.

The checked-out branch is deleted with `git branch -d` after the worktree
is gone. -k keeps it. Detached worktrees have no branch to delete. The
main worktree is never removed.

Examples:
  git-worktree.py remove fix/wifi_scan    # remove the worktree and delete the branch
  git-worktree.py remove -k fix/wifi_scan # remove the worktree, keep the branch
  git-worktree.py remove -f fix/a fix/b   # force-remove both, then delete each branch
  git-worktree.py remove                  # list linked worktrees and pick by index
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

def _color_enabled(stream: Any) -> bool:
    return (not os.environ.get("NO_COLOR")
            and hasattr(stream, "isatty")
            and stream.isatty())


def _c(code: str, text: str, *, stream: Any = sys.stdout) -> str:
    if not _color_enabled(stream):
        return text
    return f"\033[{code}m{text}\033[0m"


def _info(msg: str) -> None:
    print(f"{_c('1;32', '[INFO]')} {msg}", flush=True)


def _error(msg: str) -> None:
    print(f"{_c('1;31', '[ERROR]', stream=sys.stderr)} {msg}",
          file=sys.stderr, flush=True)


def _die(msg: str, code: int = 1) -> NoReturn:
    _error(msg)
    raise SystemExit(code)


# ---------------------------------------------------------------------------
# Git
# ---------------------------------------------------------------------------

def _git_env() -> dict[str, str]:
    env = os.environ.copy()
    env["GIT_PAGER"] = "cat"
    return env


def _fmt_git(args: list[str]) -> str:
    return "git " + " ".join(shlex.quote(a) for a in args)


def git(
    args: list[str],
    *,
    cwd: Path | str | None = None,
    capture: bool = False,
    check: bool = True,
    quiet: bool = False,
) -> subprocess.CompletedProcess[str]:
    cmd = ["git", "-c", "advice.detachedHead=false", *args]
    if not quiet:
        loc = f"  (in {cwd})" if cwd else ""
        print(f"  -> {_fmt_git(args)}{loc}", flush=True)

    kw: dict[str, Any] = {
        "cwd": str(cwd) if cwd is not None else None,
        "env": _git_env(),
        "check": False,
        "text": True,
        "encoding": "utf-8",
        "errors": "surrogateescape",
    }
    if capture:
        kw["stdout"] = subprocess.PIPE
        kw["stderr"] = subprocess.PIPE
    proc = subprocess.run(cmd, **kw)
    if check and proc.returncode != 0:
        err = ((proc.stderr or proc.stdout or "") if capture else "").strip()
        pretty = _fmt_git(args)
        if err:
            raise RuntimeError(f"{pretty}\n{err}")
        raise RuntimeError(f"{pretty} failed ({proc.returncode})")
    return proc


def find_repo_root() -> Path | None:
    proc = git(["rev-parse", "--show-toplevel"], capture=True,
               check=False, quiet=True)
    if proc.returncode != 0:
        return None
    text = proc.stdout.strip()
    return Path(text) if text else None


# ---------------------------------------------------------------------------
# Worktrees
# ---------------------------------------------------------------------------

@dataclass
class Worktree:
    path: Path
    head: str
    branch: str | None
    detached: bool
    bare: bool
    locked: bool


def _parse_porcelain(text: str) -> list[Worktree]:
    trees: list[Worktree] = []
    cur: dict[str, str] = {}

    def flush() -> None:
        raw = cur.get("worktree")
        if not raw:
            cur.clear()
            return
        trees.append(Worktree(
            path=Path(raw),
            head=cur.get("HEAD", ""),
            branch=cur.get("branch") or None,
            detached="detached" in cur,
            bare="bare" in cur,
            locked="locked" in cur,
        ))
        cur.clear()

    for line in text.splitlines():
        if not line:
            flush()
            continue
        key, _, value = line.partition(" ")
        cur[key] = value
    flush()
    return trees


def list_worktrees() -> list[Worktree]:
    proc = git(["worktree", "list", "--porcelain"],
               capture=True, quiet=True)
    return _parse_porcelain(proc.stdout)


def _is_main(wt: Worktree, trees: list[Worktree]) -> bool:
    """The main worktree is listed first. A .git directory is never linked."""
    if trees and wt.path == trees[0].path:
        return True
    return (wt.path / ".git").is_dir()


def _label(wt: Worktree) -> str:
    if wt.bare:
        name = "[bare]"
    elif wt.branch:
        name = "[" + wt.branch.removeprefix("refs/heads/") + "]"
    else:
        name = "[detached]"
    if wt.locked:
        name += " locked"
    return name


def _same_path(a: Path, b: Path) -> bool:
    if a == b:
        return True
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return False


def _branch_match(wt: Worktree, selector: str) -> bool:
    if not wt.branch:
        return False
    if selector == wt.branch:
        return True
    return selector == wt.branch.removeprefix("refs/heads/")


def _match_existing_path(selector: str, trees: list[Worktree]) -> Worktree | None:
    candidate = Path(selector).expanduser()
    if not candidate.exists():
        return None
    hits = [wt for wt in trees if _same_path(wt.path, candidate)]
    if len(hits) == 1:
        return hits[0]
    return None


def _format_hits(selector: str, hits: list[Worktree]) -> str:
    lines = [f"{selector!r} matches multiple worktrees:"]
    lines.extend(f"  {wt.path}  {_label(wt)}" for wt in hits)
    return "\n".join(lines)


def _resolve_one(selector: str, trees: list[Worktree]) -> Worktree:
    matches: list[Worktree] = []

    def add(wt: Worktree) -> None:
        if any(_same_path(wt.path, old.path) for old in matches):
            return
        matches.append(wt)

    path_hit = _match_existing_path(selector, trees)
    if path_hit is not None:
        add(path_hit)
    for wt in trees:
        if _branch_match(wt, selector):
            add(wt)

    if not matches:
        raise ValueError(f"no worktree matches {selector!r}")
    if len(matches) > 1:
        raise ValueError(_format_hits(selector, matches))
    wt = matches[0]
    if _is_main(wt, trees):
        raise ValueError(
            f"refusing to remove the main worktree: {wt.path} {_label(wt)}"
        )
    return wt


def _resolve_all(selectors: list[str], trees: list[Worktree]) -> list[Worktree]:
    chosen: list[Worktree] = []
    errors: list[str] = []
    for selector in selectors:
        try:
            wt = _resolve_one(selector, trees)
        except ValueError as exc:
            errors.append(str(exc))
            continue
        if any(_same_path(wt.path, old.path) for old in chosen):
            continue
        chosen.append(wt)
    if errors:
        _die("\n".join(errors))
    return chosen


_INDEX = re.compile(r"\d+")
_RANGE = re.compile(r"(\d+)-(\d+)")


def _expand_token(token: str, count: int) -> list[int]:
    if _INDEX.fullmatch(token):
        number = int(token)
        if not 1 <= number <= count:
            _die(f"index {token} out of range 1..{count}")
        return [number - 1]
    match = _RANGE.fullmatch(token)
    if match is None:
        _die(f"invalid index {token!r}")
    start, end = int(match.group(1)), int(match.group(2))
    if start > end or not 1 <= start <= count or not 1 <= end <= count:
        _die(f"invalid range {token} (valid 1..{count})")
    return list(range(start - 1, end))


def _parse_indices(text: str, count: int) -> list[int]:
    tokens = text.replace(",", " ").split()
    if not tokens or any(token.lower() == "q" for token in tokens):
        _die("aborted")
    ordered: list[int] = []
    seen: set[int] = set()
    for token in tokens:
        for index in _expand_token(token, count):
            if index in seen:
                continue
            seen.add(index)
            ordered.append(index)
    return ordered


def _linked_worktrees(trees: list[Worktree]) -> list[Worktree]:
    return [wt for wt in trees if not _is_main(wt, trees)]


def _pick(trees: list[Worktree]) -> list[Worktree]:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        _die("selector required when not running in a terminal")
    linked = _linked_worktrees(trees)
    if not linked:
        _die("no linked worktrees")
    main = trees[0]
    print(f"main worktree (not removable): {main.path} {_label(main)}",
          flush=True)
    print("linked worktrees:", flush=True)
    for number, wt in enumerate(linked, 1):
        print(f"  {number}  {wt.path}  {_label(wt)}", flush=True)
    try:
        answer = input("select [numbers, q to abort]: ").strip()
    except EOFError:
        _die("aborted")
    if not answer:
        _die("aborted")
    return [linked[index] for index in _parse_indices(answer, len(linked))]


def _short_branch(wt: Worktree) -> str | None:
    if not wt.branch:
        return None
    return wt.branch.removeprefix("refs/heads/")


def _delete_branch(name: str, cwd: Path | None) -> bool:
    """Safe delete. An unmerged branch is left in place."""
    proc = git(["branch", "-d", name], cwd=cwd, capture=True, check=False)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        _error(err or f"failed to delete branch {name}")
        return False
    _info(f"deleted branch {name}")
    return True


def _remove_many(chosen: list[Worktree], main: Worktree, force: int,
                 *, keep_branch: bool) -> int:
    cwd = main.path if main.path.is_dir() else None
    failed = 0
    for wt in chosen:
        args = ["worktree", "remove", *["-f"] * force, str(wt.path)]
        proc = git(args, cwd=cwd, capture=True, check=False)
        if proc.returncode != 0:
            failed += 1
            err = (proc.stderr or proc.stdout or "").strip()
            _error(err or f"failed to remove {wt.path}")
            continue
        _info(f"removed {wt.path} {_label(wt)}")
        branch = _short_branch(wt)
        if keep_branch or branch is None:
            continue
        if not _delete_branch(branch, cwd):
            failed += 1
    return 1 if failed else 0


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def cmd_remove(args: argparse.Namespace) -> int:
    root = find_repo_root()
    if root is None:
        _die("not a git repository (or any of the parent directories)")
    trees = list_worktrees()
    if not trees:
        _die("no worktrees")
    if args.selector:
        chosen = _resolve_all(args.selector, trees)
    else:
        chosen = _pick(trees)
    return _remove_many(chosen, trees[0], args.force,
                        keep_branch=args.keep_branch)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="git-worktree.py",
        description=(
            "Remove linked git worktrees. The checked-out branch is deleted "
            "with git branch -d unless -k is given. The main worktree cannot "
            "be removed."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
examples:
  %(prog)s remove fix/wifi_scan     # remove the worktree and delete the branch
  %(prog)s remove -k fix/wifi_scan  # remove the worktree, keep the branch
  %(prog)s remove -f fix/a fix/b    # force-remove both, then delete each branch
  %(prog)s remove                   # list linked worktrees and pick by index
""",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    remove = sub.add_parser(
        "remove",
        help="Remove one or more linked worktrees",
        description=(
            "Remove linked worktrees by branch name, existing path, "
            "or an interactive index list."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
examples:
  %(prog)s fix/wifi_scan      # remove the worktree and delete the branch
  %(prog)s -k fix/wifi_scan   # remove the worktree, keep the branch
  %(prog)s -f fix/a fix/b     # force-remove both, then delete each branch
  %(prog)s                    # list linked worktrees and pick by index

With no selector, stdin and stdout must be a terminal. Enter indices such
as "1 3" or "2-4". An empty line or q aborts before anything is removed.
-f once removes a dirty worktree or one with submodules. -f twice also
removes a locked worktree. The checked-out branch is then deleted with
git branch -d. -k keeps it. An unmerged branch is left in place.
""",
    )
    remove.add_argument(
        "-f",
        "--force",
        action="count",
        default=0,
        help="pass -f to git worktree remove; repeat to remove a locked worktree",
    )
    remove.add_argument(
        "-k",
        "--keep-branch",
        action="store_true",
        help="keep the branch that was checked out in the worktree",
    )
    remove.add_argument(
        "selector",
        nargs="*",
        help="branch name or existing worktree path; "
             "omit to choose by index",
    )
    remove.set_defaults(func=cmd_remove)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except RuntimeError as exc:
        _die(str(exc))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        _error("interrupted")
        raise SystemExit(130)
