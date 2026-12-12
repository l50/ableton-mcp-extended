"""The Remote Script update command (MCP_Server/install_remote_script.py).

Everything happens in temporary folders; the running-Live check gets a fake
process list, so no test looks at or touches a real Live or User Library.
"""

import datetime
import os
import subprocess
import sys
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from MCP_Server import install_remote_script as installer  # noqa: E402

OLD = b'def f(command_type):\n    if command_type == "get_session_info":\n        pass\n' \
      b'    elif command_type == "old_command":\n        pass\n'
NEW = b'def f(command_type):\n    if command_type == "get_session_info":\n        pass\n' \
      b'    elif command_type == "select_track":\n        pass\n' \
      b'    elif command_type == "get_clip_warp_markers":\n        pass\n'
NOW = datetime.datetime(2026, 12, 12, 16, 5, 9)


@pytest.fixture
def env(tmp_path):
    source = tmp_path / "repo" / "AbletonMCP_Remote_Script" / "__init__.py"
    source.parent.mkdir(parents=True)
    source.write_bytes(NEW)
    library = tmp_path / "home" / "Music" / "Ableton" / "User Library"
    (library / "Remote Scripts").mkdir(parents=True)
    script_dir = library / "Remote Scripts" / "AbletonMCP"
    lines = []
    env = MagicMock()
    env.tmp = tmp_path
    env.source = str(source)
    env.home = str(tmp_path / "home")
    env.library = library
    env.script_dir = script_dir
    env.lines = lines

    def run(target=None, **kwargs):
        kwargs.setdefault("apps", [])
        kwargs.setdefault("now", NOW)
        return installer.install(
            str(target or script_dir), source=env.source, home=env.home,
            out=lines.append, **kwargs)

    env.run = run
    return env


def test_fresh_install(env):
    assert env.run(commit="abc1234") == 0
    assert (env.script_dir / "__init__.py").read_bytes() == NEW
    assert oct((env.script_dir / "__init__.py").stat().st_mode & 0o777) == "0o644"
    text = "\n".join(env.lines)
    assert "  new copy: 7 lines, sha256 " in text and ", commit abc1234" in text
    assert "no earlier copy was there" in text
    assert env.lines[-1] == "Restart Live so it loads the new Remote Script."
    assert [p.name for p in env.script_dir.iterdir()] == ["__init__.py"]


def test_update_backs_up_and_reports_what_changed(env):
    env.script_dir.mkdir()
    old = env.script_dir / "__init__.py"
    old.write_bytes(OLD)
    os.utime(old, (1796462537, 1796462537))
    cache = env.script_dir / "__pycache__"
    cache.mkdir()
    (cache / "__init__.cpython-311.pyc").write_bytes(b"stale")

    assert env.run() == 0

    backup = env.script_dir / "__init__.py.bak-20261212-160509"
    assert backup.read_bytes() == OLD
    assert backup.stat().st_mtime == 1796462537
    assert old.read_bytes() == NEW
    assert not cache.exists()
    text = "\n".join(env.lines)
    assert "  old copy: 5 lines, sha256 " in text
    assert f"  old copy backed up to {backup}" in text
    assert "  commands added (2): get_clip_warp_markers, select_track" in text
    assert "  commands removed (1): old_command" in text
    assert f"  removed {cache}" in text


def test_backup_names_never_collide(env):
    env.script_dir.mkdir()
    (env.script_dir / "__init__.py").write_bytes(OLD)
    (env.script_dir / "__init__.py.bak-20261212-160509").write_bytes(b"earlier")
    assert env.run() == 0
    assert (env.script_dir / "__init__.py.bak-20261212-160509").read_bytes() == b"earlier"
    assert (env.script_dir / "__init__.py.bak-20261212-160509-1").read_bytes() == OLD


def test_identical_copy_is_left_alone(env):
    env.script_dir.mkdir()
    (env.script_dir / "__init__.py").write_bytes(NEW)
    assert env.run(apps=["/Applications/Ableton Live 12 Suite.app"]) == 0
    assert "is already this checkout's Remote Script" in env.lines[0]
    assert sorted(p.name for p in env.script_dir.iterdir()) == ["__init__.py"]


def test_unreadable_old_commands(env):
    env.script_dir.mkdir()
    (env.script_dir / "__init__.py").write_bytes(b"def broken(:\n")
    assert env.run() == 0
    assert "  commands: could not read the old copy's commands" in env.lines


def test_missing_library_is_an_error(env):
    assert env.run(target=env.tmp / "nowhere" / "Remote Scripts" / "AbletonMCP") == 1
    assert env.lines[0].startswith("error: ") and env.lines[0].endswith("does not exist")


def test_missing_source_is_an_error(env):
    env.source = str(env.tmp / "missing.py")
    assert env.run() == 1
    assert env.lines[0].startswith("error: cannot read the Remote Script to install")


def test_failed_write_leaves_no_temporary_file(env, monkeypatch):
    env.script_dir.mkdir()
    (env.script_dir / "__init__.py").write_bytes(OLD)
    monkeypatch.setattr(installer.os, "replace", MagicMock(side_effect=OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        env.run()
    assert sorted(p.name for p in env.script_dir.iterdir()) == [
        "__init__.py", "__init__.py.bak-20261212-160509"]
    assert (env.script_dir / "__init__.py").read_bytes() == OLD


# ── Live running ─────────────────────────────────────────────────────

LIVE_APP = "/Applications/Ableton Live 12 Suite.app"


def test_refuses_while_live_runs_from_the_default_library(env, monkeypatch):
    monkeypatch.setattr(installer, "default_user_library", lambda platform=None: str(env.library))
    env.script_dir.mkdir()
    (env.script_dir / "__init__.py").write_bytes(OLD)
    assert env.run(apps=[LIVE_APP]) == installer.EXIT_LIVE_RUNNING
    assert env.lines[0].startswith(f"refused: Live is running ({LIVE_APP})")
    assert "--confirm-live-running" in env.lines[0]
    assert (env.script_dir / "__init__.py").read_bytes() == OLD


def test_confirmation_flag_installs_while_live_runs(env, monkeypatch):
    monkeypatch.setattr(installer, "default_user_library", lambda platform=None: str(env.library))
    assert env.run(apps=[LIVE_APP], confirm_live_running=True) == 0
    assert (env.script_dir / "__init__.py").read_bytes() == NEW


def test_refuses_for_the_library_named_in_live_preferences(env):
    prefs = env.tmp / "home" / "Library" / "Preferences" / "Ableton" / "Live 12.4.16"
    prefs.mkdir(parents=True)
    other = env.tmp / "Elsewhere"
    (other / "User Library" / "Remote Scripts").mkdir(parents=True)
    (prefs / "Library.cfg").write_text(
        '<?xml version="1.0"?><Ableton><ContentLibrary><UserLibrary><LibraryProject Id="0">'
        f'<ProjectName Value="User Library" /><ProjectPath Value="{other}" />'
        "</LibraryProject></UserLibrary></ContentLibrary></Ableton>")
    target = other / "User Library" / "Remote Scripts" / "AbletonMCP"
    assert env.run(target=target, apps=[LIVE_APP]) == installer.EXIT_LIVE_RUNNING


def test_refuses_for_the_running_app_bundle(env):
    app = env.tmp / "Live.app"
    (app / "Contents" / "App-Resources" / "MIDI Remote Scripts").mkdir(parents=True)
    target = app / "Contents" / "App-Resources" / "MIDI Remote Scripts" / "AbletonMCP"
    assert env.run(target=target, apps=[str(app)]) == installer.EXIT_LIVE_RUNNING
    assert env.run(target=target, apps=[str(app)], confirm_live_running=True) == 0


def test_installs_elsewhere_while_live_runs(env, monkeypatch):
    monkeypatch.setattr(installer, "default_user_library", lambda platform=None: "/nope")
    assert env.run(apps=[LIVE_APP]) == 0


def test_unknown_live_state_is_noted(env):
    assert env.run(apps=None) == 0
    assert env.lines[0] == "note: could not check whether Live is running"


# ── helpers ──────────────────────────────────────────────────────────


def test_default_user_library_per_platform():
    assert installer.default_user_library("darwin").endswith(
        os.path.join("Music", "Ableton", "User Library"))
    assert installer.default_user_library("win32").endswith(
        os.path.join("Documents", "Ableton", "User Library"))
    assert installer.script_dir_for("/L").endswith(os.path.join("Remote Scripts", "AbletonMCP"))


def test_running_live_apps_from_the_process_list():
    ps = "\n".join([
        "/Applications/Ableton Live 12 Suite.app/Contents/MacOS/Live",
        "/Applications/Ableton Live 12 Suite.app/Contents/MacOS/Live -x",
        "/Applications/Ableton Live 12 Suite.app/Contents/App-Resources/Extensions/X",
        "/usr/bin/vim Live",
    ])
    assert installer.running_live_apps(lambda: ps) == ["/Applications/Ableton Live 12 Suite.app"]
    assert installer.running_live_apps(lambda: "") == []

    def broken():
        raise OSError("no ps")

    assert installer.running_live_apps(broken) is None


def test_ps_lists_every_process(monkeypatch):
    run = MagicMock(return_value=MagicMock(stdout="a\nb\n"))
    monkeypatch.setattr(installer.subprocess, "run", run)
    assert installer._ps() == "a\nb\n"
    assert run.call_args.args[0] == ["ps", "-axo", "args="]


def test_configured_user_libraries_reads_every_live_version(tmp_path):
    base = tmp_path / "Library" / "Preferences" / "Ableton"
    for version, body in [
        ("Live 12.4.16", '<LibraryProject><ProjectName Value="User Library" />'
                         '<ProjectPath Value="/A" /></LibraryProject>'),
        ("Live 12.3.2", '<LibraryProject><ProjectName Value="Lib" />'
                        '<ProjectPath Value="/B" /></LibraryProject>'
                        '<LibraryProject><ProjectPath Value="/C" /></LibraryProject>'),
        ("Live 12.4.1", '<LibraryProject><ProjectName Value="User Library" />'
                        '<ProjectPath Value="/A" /></LibraryProject>'),
    ]:
        (base / version).mkdir(parents=True)
        (base / version / "Library.cfg").write_text(f"<Ableton>{body}</Ableton>")
    (base / "Live 11").mkdir()
    (base / "Live 11" / "Library.cfg").write_text("<not xml")
    assert installer.configured_user_libraries(str(tmp_path)) == [
        os.path.join("/A", "User Library"), os.path.join("/B", "Lib")]


def test_git_commit(monkeypatch):
    replies = iter([MagicMock(stdout="abc1234\n"), MagicMock(stdout="")])
    monkeypatch.setattr(installer.subprocess, "run", lambda *a, **k: next(replies))
    assert installer._git_commit("/repo") == "abc1234"
    replies = iter([MagicMock(stdout="abc1234\n"), MagicMock(stdout=" M x\n")])
    assert installer._git_commit("/repo") == "abc1234 with local changes"

    def fail(*a, **k):
        raise subprocess.CalledProcessError(128, "git")

    monkeypatch.setattr(installer.subprocess, "run", fail)
    assert installer._git_commit("/repo") is None


def test_main_with_a_user_library(env, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(installer, "running_live_apps", lambda: [])
    monkeypatch.setattr(installer, "_git_commit", lambda repo: "abc1234")
    monkeypatch.setattr(installer, "install", lambda d, **kw: calls.append((d, kw)) or 0)
    assert installer.main(["--user-library", str(env.library)]) == 0
    assert calls == [(str(env.script_dir), {
        "confirm_live_running": False, "apps": [], "commit": "abc1234"})]


def test_main_with_a_script_dir_and_confirmation(env, monkeypatch):
    calls = []
    monkeypatch.setattr(installer, "running_live_apps", lambda: None)
    monkeypatch.setattr(installer, "_git_commit", lambda repo: None)
    monkeypatch.setattr(installer, "install", lambda d, **kw: calls.append((d, kw)) or 3)
    assert installer.main(["--script-dir", "~/X/AbletonMCP", "--confirm-live-running"]) == 3
    assert calls[0][0] == os.path.expanduser("~/X/AbletonMCP")
    assert calls[0][1]["confirm_live_running"] is True


def test_main_rejects_both_locations():
    with pytest.raises(SystemExit) as raised:
        installer.main(["--user-library", "/a", "--script-dir", "/b"])
    assert raised.value.code == 2


def test_main_installs_the_real_script_into_a_temporary_library(tmp_path, monkeypatch, capsys):
    (tmp_path / "Remote Scripts").mkdir()
    monkeypatch.setattr(installer, "running_live_apps", lambda: [])
    monkeypatch.setattr(installer, "_git_commit", lambda repo: "abc1234")
    assert installer.main(["--user-library", str(tmp_path)]) == 0
    installed = tmp_path / "Remote Scripts" / "AbletonMCP" / "__init__.py"
    with open(installer.SOURCE, "rb") as f:
        assert installed.read_bytes() == f.read()
    assert "Installed " in capsys.readouterr().out
