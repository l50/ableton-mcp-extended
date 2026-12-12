"""Install this checkout's AbletonMCP Remote Script into Live.

Copies ``AbletonMCP_Remote_Script/__init__.py`` into a Live User Library's
``Remote Scripts/AbletonMCP/`` folder (or any AbletonMCP folder given with
``--script-dir``), keeps the old copy as ``__init__.py.bak-YYYYMMDD-HHMMSS``,
removes the folder's ``__pycache__`` so Live cannot keep loading the old
compiled script, and prints what changed. Live loads the new script when it
restarts.

It refuses to replace a script Live may have loaded while Live is running
unless ``--confirm-live-running`` is given.

Run it by path with any Python 3 (``python3 MCP_Server/install_remote_script.py``)
or as ``ableton-mcp-install-remote-script``. It uses only the standard library.
"""

from __future__ import annotations

import argparse
import ast
import datetime
import glob
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Callable, Sequence

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE = os.path.join(REPO_ROOT, "AbletonMCP_Remote_Script", "__init__.py")
SCRIPT_FOLDER = "AbletonMCP"
BACKUP_SUFFIX = ".bak-"
EXIT_ERROR = 1
EXIT_LIVE_RUNNING = 3


def default_user_library(platform: str = sys.platform) -> str:
    """Where Live puts the User Library unless told otherwise."""
    if platform == "win32":
        return os.path.expanduser(os.path.join("~", "Documents", "Ableton", "User Library"))
    return os.path.expanduser(os.path.join("~", "Music", "Ableton", "User Library"))


def script_dir_for(user_library: str) -> str:
    """The AbletonMCP folder inside a User Library."""
    return os.path.join(user_library, "Remote Scripts", SCRIPT_FOLDER)


def handled_commands(source: str) -> set[str] | None:
    """The commands a Remote Script's source dispatches on, or None if unreadable."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    found = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Compare)
            and isinstance(node.left, ast.Name)
            and node.left.id == "command_type"
        ):
            for index, op in enumerate(node.ops):
                value = node.comparators[index]
                if isinstance(op, ast.Eq) and isinstance(value, ast.Constant):
                    found.add(value.value)
    return found


def running_live_apps(list_processes: Callable[[], str] | None = None) -> list[str] | None:
    """App bundles of running Live processes; None when this cannot be checked."""
    try:
        output = (list_processes or _ps)()
    except (OSError, subprocess.SubprocessError):
        return None
    apps = []
    for line in output.splitlines():
        marker = line.find(".app/Contents/MacOS/Live")
        if marker != -1:
            app = line[: marker + len(".app")].strip()
            if app not in apps:
                apps.append(app)
    return apps


def _ps() -> str:
    return subprocess.run(
        ["ps", "-axo", "args="], capture_output=True, text=True, check=True, timeout=10
    ).stdout


def configured_user_libraries(home: str) -> list[str]:
    """User Libraries named in Live's preferences (Library.cfg), newest Live first."""
    libraries = []
    pattern = os.path.join(home, "Library", "Preferences", "Ableton", "Live *", "Library.cfg")
    for cfg in sorted(glob.glob(pattern), reverse=True):
        try:
            root = ET.parse(cfg).getroot()
        except (ET.ParseError, OSError):
            continue
        for project in root.iter("LibraryProject"):
            path = project.find("ProjectPath")
            name = project.find("ProjectName")
            if path is None or name is None:
                continue
            library = os.path.join(path.get("Value", ""), name.get("Value", ""))
            if library not in libraries:
                libraries.append(library)
    return libraries


def live_load_roots(apps: Sequence[str], home: str, platform: str = sys.platform) -> list[str]:
    """Folders a running Live loads Remote Scripts from."""
    roots = list(apps)
    roots.append(os.path.join(home, "Library", "Preferences", "Ableton"))
    roots.extend(configured_user_libraries(home))
    roots.append(default_user_library(platform))
    return roots


def _inside(path: str, root: str) -> bool:
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _describe(data: bytes) -> str:
    lines = data.count(b"\n")
    return f"{lines:,} lines, sha256 {hashlib.sha256(data).hexdigest()[:12]}"


def _git_commit(repo: str) -> str | None:
    try:
        commit = subprocess.run(
            ["git", "-C", repo, "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "-C", repo, "status", "--porcelain", "--", SOURCE],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return f"{commit} with local changes" if dirty else commit


def _backup_path(target: str, now: datetime.datetime) -> str:
    base = target + BACKUP_SUFFIX + now.strftime("%Y%m%d-%H%M%S")
    path, n = base, 1
    while os.path.exists(path):
        path, n = f"{base}-{n}", n + 1
    return path


def _command_lines(old: bytes, new: bytes) -> list[str]:
    before = handled_commands(old.decode("utf-8", "replace"))
    after = handled_commands(new.decode("utf-8", "replace"))
    if before is None or after is None:
        return ["  commands: could not read the old copy's commands"]
    added, removed = sorted(after - before), sorted(before - after)
    return [
        f"  commands added ({len(added)}): {', '.join(added) or 'none'}",
        f"  commands removed ({len(removed)}): {', '.join(removed) or 'none'}",
    ]


def install(
    script_dir: str,
    *,
    source: str = SOURCE,
    confirm_live_running: bool = False,
    apps: Sequence[str] | None = None,
    home: str | None = None,
    now: datetime.datetime | None = None,
    commit: str | None = None,
    out: Callable[[str], None] = print,
) -> int:
    """Install ``source`` as ``script_dir/__init__.py``; return an exit status."""
    home = home or os.path.expanduser("~")
    try:
        with open(source, "rb") as f:
            new = f.read()
    except OSError as e:
        out(f"error: cannot read the Remote Script to install: {e}")
        return EXIT_ERROR
    parent = os.path.dirname(script_dir.rstrip(os.sep))
    if not os.path.isdir(parent):
        out(f"error: {parent} does not exist")
        return EXIT_ERROR
    target = os.path.join(script_dir, "__init__.py")
    old = None
    if os.path.exists(target):
        with open(target, "rb") as f:
            old = f.read()
        if old == new:
            out(f"{target} is already this checkout's Remote Script ({_describe(new)}).")
            return 0
    if apps is None:
        out("note: could not check whether Live is running")
    elif apps and not confirm_live_running:
        roots = live_load_roots(apps, home)
        if any(_inside(script_dir, root) for root in roots):
            out(
                f"refused: Live is running ({', '.join(apps)}) and may have loaded the Remote "
                f"Script in {script_dir}. Quit Live first, or pass --confirm-live-running to "
                "replace it anyway; Live keeps using the old script until it restarts."
            )
            return EXIT_LIVE_RUNNING

    os.makedirs(script_dir, exist_ok=True)
    lines = [f"Installed {source}", f"  to {target}"]
    revision = f", commit {commit}" if commit else ""
    lines.append(f"  new copy: {_describe(new)}{revision}")
    if old is not None:
        backup = _backup_path(target, now or datetime.datetime.now())
        shutil.copy2(target, backup)
        modified = datetime.datetime.fromtimestamp(os.path.getmtime(target))
        lines.append(f"  old copy: {_describe(old)}, modified {modified:%Y-%m-%d %H:%M}")
        lines.append(f"  old copy backed up to {backup}")
        lines.extend(_command_lines(old, new))
    else:
        lines.append("  no earlier copy was there")
    fd, tmp = tempfile.mkstemp(dir=script_dir, prefix=".__init__.py.")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(new)
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    cache = os.path.join(script_dir, "__pycache__")
    if os.path.isdir(cache):
        shutil.rmtree(cache)
        lines.append(f"  removed {cache}")
    lines.append("Restart Live so it loads the new Remote Script.")
    for line in lines:
        out(line)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(
        prog="ableton-mcp-install-remote-script",
        description="Install this checkout's AbletonMCP Remote Script, keeping a backup.",
    )
    where = parser.add_mutually_exclusive_group()
    where.add_argument(
        "--user-library",
        default=default_user_library(),
        help="Live User Library to install into, as Remote Scripts/AbletonMCP "
        "(default: %(default)s)",
    )
    where.add_argument(
        "--script-dir",
        help="install into this AbletonMCP folder instead, e.g. the copy Live loaded "
        "as get_server_info reports it",
    )
    parser.add_argument(
        "--confirm-live-running",
        action="store_true",
        help="replace the script even though Live is running from that location",
    )
    args = parser.parse_args(argv)
    script_dir = os.path.abspath(
        os.path.expanduser(args.script_dir or script_dir_for(args.user_library))
    )
    return install(
        script_dir,
        confirm_live_running=args.confirm_live_running,
        apps=running_live_apps(),
        commit=_git_commit(REPO_ROOT),
    )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
