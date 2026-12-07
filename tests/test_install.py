"""Set up SAM Daybook: daybook/install.py and usb/Set up SAM Daybook.cmd install the app on this PC with no admin rights.

Every test installs into its own temp folder, and LOCALAPPDATA is a temp folder too (conftest). The autouse sandbox
points the desktop and Start menu folders at temp folders, never lets the Startup folder be used, and records starts
instead of starting anything, so nothing here touches a real shortcut or starts a copy of SAM Daybook. The .cmd runs
(cmd.exe with no window) use temp folders only: their copies of the .cmd echo each command that would run a program
from the stand-in drive, and the last test runs the real file with a runtime built from this PC's Python, with
--no-shortcuts and --no-start, then deletes every folder it made.
"""
from __future__ import annotations

import contextlib
import importlib.util
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Dict, Optional

import pytest

from daybook import install, places, shortcuts
from daybook.__main__ import InstanceLock

ROOT = Path(__file__).resolve().parent.parent
SET_UP_CMD = ROOT / "usb" / "Set up SAM Daybook.cmd"
START_HERE = ROOT / "usb" / "Start here.txt"
SETUP = "%LOCALAPPDATA%\\Programs\\SAM Daybook.setup"
INSTALLER = f'"{SETUP}\\runtime\\python.exe" -m daybook.install'
ROBOCOPY = '"%SystemRoot%\\System32\\robocopy.exe"'
quiet = dict(verify=False, start=False, make_shortcuts=False)

# What the .cmd says itself, and the "Set up, failed" form for its own two refusals. 
# Set up may run from a folder extracted from a .zip as well as from a drive, so no sentence names a drive;
# and none sends someone who downloaded it to a person they may not know.
SETTING_UP = "Setting up SAM Daybook on this PC."
COPY_FAILED = ("Set up could not copy SAM Daybook to this PC (robocopy error {code}). Your notes were not changed. "
               "Try again, or download SAM Daybook again.")
NO_APP_FOLDER = ("Set up did not finish: the SAM Daybook folder beside it is missing or incomplete. Your existing copy "
                 "and your notes were not changed. If you opened Set up from a .zip file, extract the whole .zip file "
                 "first.")
NO_LOCAL_APP_DATA = ("Set up did not finish: the LOCALAPPDATA folder was not found. Your existing copy and your notes "
                     "were not changed. Ask whoever supports this PC.")
# What the installer ends with 
DONE = ("SAM Daybook is set up in {target}. It is starting now. The files you ran Set up from are no longer needed. "
        "Press any key to close this window.")
DONE_NOT_STARTED = ("SAM Daybook is set up in {target}. The files you ran Set up from are no longer needed. Press any "
                    "key to close this window.")
NO_SHORTCUTS = ("SAM Daybook is set up in {target}, but Windows did not allow the desktop icon. Start it with Start "
                "SAM Daybook in that folder. The files you ran Set up from are no longer needed.")
MARK = "[ZoneTransfer]\r\nZoneId=3\r\n"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def sandbox(monkeypatch, tmp_path):
    """Desktop and Start menu folders in tmp_path, the Startup folder refused, starts recorded (never run), and
    renames retried with no wait. The originals of start_app and RENAME_WAIT_S are kept for the tests of them."""
    desktop, programs = tmp_path / "Desktop", tmp_path / "Start Menu" / "Programs"
    desktop.mkdir()
    programs.mkdir(parents=True)
    started = []

    def no_startup():
        raise AssertionError("Set up must never use the Startup folder")

    for module in (places, shortcuts):
        monkeypatch.setattr(module, "desktop_folder", lambda: desktop)
        monkeypatch.setattr(module, "startup_folder", no_startup)
    monkeypatch.setattr(places, "programs_folder", lambda: programs)
    real = SimpleNamespace(start_app=install.start_app, rename_wait_s=install.RENAME_WAIT_S)
    monkeypatch.setattr(install, "start_app", started.append)
    monkeypatch.setattr(install, "RENAME_WAIT_S", 0)
    return SimpleNamespace(desktop=desktop, programs=programs, started=started, real=real)


def mark(path: Path) -> None:
    """Give path the download mark Windows adds to a file from the web (a Zone.Identifier stream)."""
    with open(str(path) + ":Zone.Identifier", "w", encoding="ascii") as fh:
        fh.write(MARK)


def has_stream(path: Path) -> bool:
    try:
        with open(str(path) + ":Zone.Identifier", "rb"):
            return True
    except OSError:
        return False


@pytest.fixture
def payload(tmp_path):
    """A stand-in for the drive's SAM Daybook folder: the code, the page with a download mark (as after a .zip from
    the web), and runtime\\pythonw.exe as a stub that never runs."""
    root = tmp_path / "payload"
    for rel, data in (("daybook/__init__.py", b'__version__ = "1.0.0"\n'), ("web/index.html", b"<!doctype html>\n"),
                      ("runtime/pythonw.exe", b"a stand-in, never run")):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
    mark(root / "web" / "index.html")
    return root


def count(folder: Path) -> int:
    return sum(1 for p in folder.rglob("*") if p.is_file())


def tree(folder: Path) -> Dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def snapshot(folder: Path) -> Dict[str, tuple]:
    """Every entry under folder with its size and change time: equal snapshots mean nothing was written there."""
    return {p.relative_to(folder).as_posix(): (p.is_dir(), p.stat().st_size, p.stat().st_mtime_ns)
            for p in sorted(folder.rglob("*"))}


def norm(path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def beside(target: Path, suffix: str) -> Path:
    return Path(f"{target}{suffix}")


@contextlib.contextmanager
def held(lock: InstanceLock):
    """Hold the instance lock for the block, as a running SAM Daybook does."""
    assert lock.acquire()
    try:
        yield lock
    finally:
        lock.release()


def lock_of_installed_copy() -> InstanceLock:
    """The instance lock of the copy Set up installs: it keeps its data in LOCALAPPDATA (places.data_dirs)."""
    return InstanceLock(places.data_dirs(install.default_target())[0] / "instance.lock")


def refuse_renames_from(*sources: Path, times: Optional[int] = None):
    """An os.replace that raises PermissionError when one of sources is moved (the first `times` times, else always),
    as when antivirus or a running program holds a file inside it."""
    real_replace, refused = os.replace, []

    def replace(src, dst, *args, **kwargs):
        if Path(src) in sources and (times is None or len(refused) < times):
            refused.append(Path(src))
            raise PermissionError(13, "The process cannot access the file because it is being used by another "
                                      "process", str(src))
        return real_replace(src, dst, *args, **kwargs)

    return replace, refused


# ---------------------------------------------------------------------------
# install()
# ---------------------------------------------------------------------------

def test_install_copies_the_payload_and_strips_web_marks(payload, tmp_path):
    r = install.install(payload, tmp_path / "Programs" / "SAM Daybook", **quiet)
    assert r["marks_removed"] == 1 and not has_stream(tmp_path / "Programs" / "SAM Daybook" / "web" / "index.html")
    target = tmp_path / "Programs" / "SAM Daybook"
    assert r == {"target": str(target), "files": 3, "bytes": sum(len(b) for b in tree(payload).values()),
                 "marks_removed": 1, "shortcuts": {}, "started": False}
    assert tree(target) == tree(payload)
    assert has_stream(payload / "web" / "index.html")                    # the folder it copies from is not changed
    assert [p.name for p in target.parent.iterdir()] == ["SAM Daybook"]  # no .new or .old left
    assert not (places.local_app_data() / "SAM Daybook").exists()        # no lock file yet: nothing made there


def test_install_works_in_a_folder_with_spaces_and_non_ascii(payload, tmp_path):
    assert install.install(payload, tmp_path / "D\u00e2ybook copy (1)" / "SAM Daybook", **quiet)["files"] == count(payload)


def test_an_update_keeps_data_and_replaces_code(payload, tmp_path):
    target = install.default_target()
    install.install(payload, target, **quiet)
    (target / "old_only.txt").write_text("from the version before", encoding="utf-8")
    data = places.data_dirs(target)[0]
    assert data == places.local_app_data() / "SAM Daybook" / "data"     # an installed copy keeps no data inside
    data.mkdir(parents=True)
    (data / "daybook.db").write_bytes(b"the notes")
    (data / "instance.lock").touch()                                     # left by the last run; nobody holds it
    before = snapshot(data)
    (payload / "daybook" / "__init__.py").write_text('__version__ = "1.0.1"\n', encoding="utf-8")
    install.install(payload, target, **quiet)
    assert not (target / "old_only.txt").exists() and tree(target) == tree(payload)
    assert snapshot(data) == before and (data / "daybook.db").read_bytes() == b"the notes"
    assert [p.name for p in target.parent.iterdir()] == ["SAM Daybook"]


def test_install_refuses_while_the_installed_app_runs(payload, tmp_path):
    with held(lock_of_installed_copy()), pytest.raises(install.InstallError, match="Quit it") as refused:
        install.install(payload, install.default_target(), **quiet)
    assert str(refused.value) == install.APP_OPEN
    assert not install.default_target().exists() and not beside(install.default_target(), ".new").exists()


def test_set_up_from_a_newer_folder_updates_an_older_install(payload, tmp_path, sandbox, monkeypatch, capsys):
    """Start here's update line ("To update, quit SAM Daybook and run Set up from the new version. Your
    notes stay."): Set up from a newer version's folder over a copy installed from an older one replaces the program
    folder whole, leaves %LOCALAPPDATA%\\SAM Daybook (the database with the notes and settings, the logs, the daily
    backups) exactly as it was, and the same two icons start the new copy. While the older copy runs, Set up refuses
    with APP_OPEN and changes nothing."""
    monkeypatch.setattr(install, "check_copy", lambda folder: None)          # the stand-in runtime never runs
    target = install.default_target()
    older, newer = tmp_path / "1.0.0" / "SAM Daybook", tmp_path / "1.0.1" / "SAM Daybook"
    shutil.copytree(payload, older)
    (older / "daybook" / "only_before.py").write_text("# gone in the newer version\n", encoding="utf-8")
    shutil.copytree(payload, newer)
    (newer / "daybook" / "__init__.py").write_text('__version__ = "1.0.1"\n', encoding="utf-8")
    (newer / "web" / "only_after.js").write_text("// new in the newer version\n", encoding="utf-8")
    assert install.main(["--source", str(older)]) == 0
    icons = [sandbox.desktop / "SAM Daybook.lnk", sandbox.programs / "SAM Daybook.lnk"]
    assert all(lnk.is_file() for lnk in icons) and sandbox.started == [target] and tree(target) == tree(older)
    # the older copy in use: its database (notes and settings), the lock it leaves, a daily backup and its log
    home = places.local_app_data() / "SAM Daybook"
    assert places.data_dirs(target) == (home / "data", home / "logs")
    for rel, data in (("data/daybook.db", b"notes and settings"), ("data/instance.lock", b""),
                      ("data/backups/daybook_2026-11-16.db", b"a daily backup"), ("logs/app.log", b"started\n")):
        (home / rel).parent.mkdir(parents=True, exist_ok=True)
        (home / rel).write_bytes(data)
    before = snapshot(home)
    capsys.readouterr()
    with held(lock_of_installed_copy()):                                     # the older copy is still open
        assert install.main(["--source", str(newer)]) == 1
    assert capsys.readouterr().out.strip() == install.APP_OPEN
    assert tree(target) == tree(older) and snapshot(home) == before and sandbox.started == [target]
    # quit, then Set up from the new version
    assert install.main(["--source", str(newer)]) == 0
    assert capsys.readouterr().out.strip() == install.DONE.format(target=target)
    assert tree(target) == tree(newer) and not (target / "daybook" / "only_before.py").exists()
    assert snapshot(home) == before and [p.name for p in target.parent.iterdir()] == ["SAM Daybook"]
    assert [p.name for p in sandbox.desktop.iterdir()] == [p.name for p in sandbox.programs.iterdir()] == \
        ["SAM Daybook.lnk"]
    for lnk in icons:                                                        # they start the copy that is there now
        info = shortcuts.read_shortcut(lnk)
        assert norm(info["TargetPath"]) == norm(target / "runtime" / "pythonw.exe")
        assert (info["Arguments"], norm(info["WorkingDirectory"])) == ("-m daybook", norm(target))
    assert sandbox.started == [target, target]


def test_install_refuses_onedrive_and_network_targets(payload, tmp_path, monkeypatch):
    monkeypatch.setenv("OneDriveCommercial", str(tmp_path / "od"))
    for target in (tmp_path / "od" / "SAM Daybook", Path(r"\\server\share\SAM Daybook")):
        with pytest.raises(install.InstallError, match="will not install into"):
            install.install(payload, target, **quiet)
    assert not (tmp_path / "od").exists()
    with pytest.raises(install.InstallError) as refused:     # the network path is judged from its text: no server asked
        install.install(payload, Path(r"\\server\share\SAM Daybook"), **quiet)
    assert str(refused.value) == install.BAD_TARGET.format(target=r"\\server\share\SAM Daybook",
                                                           reason="on a network drive")


def test_a_target_on_a_removable_drive_is_refused(payload, tmp_path, monkeypatch):
    monkeypatch.setattr(places, "drive_type", lambda path: "removable")
    with pytest.raises(install.InstallError) as refused:
        install.install(payload, tmp_path / "SAM Daybook", **quiet)
    assert str(refused.value) == install.BAD_TARGET.format(target=tmp_path / "SAM Daybook",
                                                           reason="on a removable drive")
    assert not (tmp_path / "SAM Daybook").exists() and not beside(tmp_path / "SAM Daybook", ".new").exists()


def test_a_target_that_keeps_notes_inside_is_never_replaced(payload, tmp_path):
    target = tmp_path / "SAM Daybook"; (target / "data").mkdir(parents=True); (target / "data" / "daybook.db").touch()
    with pytest.raises(install.InstallError, match="has a data folder"):
        install.install(payload, target, **quiet)
    assert (target / "data" / "daybook.db").is_file()
    assert [p.name for p in target.iterdir()] == ["data"] and not beside(target, ".new").exists()


def test_install_never_replaces_a_folder_that_is_not_sam_daybook(payload, tmp_path):
    """Set up replaces the whole target folder, so a folder that holds anything but a copy of SAM Daybook is refused,
    and so is a file in its place. An empty folder is fine."""
    other = tmp_path / "Projects"
    other.mkdir()
    (other / "plan.docx").write_bytes(b"the user's own file")
    a_file = tmp_path / "SAM Daybook"
    a_file.write_text("a file, not a folder", encoding="utf-8")
    for target, reason in ((other, "a folder with other files in it"), (a_file, "a file, not a folder")):
        with pytest.raises(install.InstallError) as refused:
            install.install(payload, target, **quiet)
        assert str(refused.value) == install.BAD_TARGET.format(target=target, reason=reason)
    assert tree(other) == {"plan.docx": b"the user's own file"}
    assert a_file.read_text(encoding="utf-8") == "a file, not a folder"
    empty = tmp_path / "Empty"
    empty.mkdir()
    install.install(payload, empty, **quiet)
    assert tree(empty) == tree(payload)


def test_install_refuses_the_folder_it_copies_from(payload, tmp_path):
    """The source itself, a folder inside it, a folder above it, and the source used as the target's .new or .old
    folder (which Set up deletes) are all refused before anything is written."""
    before = tree(payload)
    aside = tmp_path / "Copy"
    shutil.copytree(payload, beside(aside, ".old"))
    cases = ((payload, payload, "the folder Set up copies from"),
             (payload, payload / "SAM Daybook", f"too close to {payload}, the folder Set up copies from"),
             (payload, tmp_path, f"too close to {payload}, the folder Set up copies from"),
             (beside(aside, ".old"), aside, f"too close to {beside(aside, '.old')}, the folder Set up copies from"))
    for source, target, reason in cases:
        with pytest.raises(install.InstallError) as refused:
            install.install(source, target, **quiet)
        assert str(refused.value) == install.BAD_TARGET.format(target=target, reason=reason)
    assert tree(payload) == before and tree(beside(aside, ".old")) == before
    assert not (payload / "SAM Daybook").exists() and not aside.exists()


def test_a_failed_swap_puts_the_old_copy_back(payload, tmp_path, monkeypatch):
    target = tmp_path / "SAM Daybook"; install.install(payload, target, **quiet); before = sorted(target.rglob("*"))
    replace, refused = refuse_renames_from(beside(target, ".new"))
    monkeypatch.setattr(os, "replace", replace)                          # <target>.new cannot move into place
    with pytest.raises(install.InstallError, match="not changed"):
        install.install(payload, target, **quiet)
    assert sorted(target.rglob("*")) == before and not Path(str(target) + ".new").exists()
    assert len(refused) == install.RENAME_TRIES and not beside(target, ".old").exists()


def test_when_the_old_copy_cannot_go_back_set_up_says_where_it_is(payload, tmp_path, monkeypatch):
    """The rename back fails too: Set up does not claim that nothing changed, and running it again puts it right."""
    target = tmp_path / "SAM Daybook"
    install.install(payload, target, **quiet)
    real_replace = os.replace
    replace, _ = refuse_renames_from(beside(target, ".new"), beside(target, ".old"))
    monkeypatch.setattr(os, "replace", replace)
    with pytest.raises(install.InstallError) as failed:
        install.install(payload, target, **quiet)
    assert str(failed.value) == install.MOVED_ASIDE.format(target=target, old=beside(target, ".old"))
    assert "Your existing copy and your notes were not changed" not in str(failed.value)
    assert not target.exists() and tree(beside(target, ".old")) == tree(payload)
    assert not beside(target, ".new").exists()
    monkeypatch.setattr(os, "replace", real_replace)                     # Windows lets go: Set up runs again
    install.install(payload, target, **quiet)
    assert tree(target) == tree(payload) and not beside(target, ".old").exists()


def test_a_rename_waits_while_a_file_is_held_briefly(payload, tmp_path, monkeypatch, sandbox):
    assert (install.RENAME_TRIES, sandbox.real.rename_wait_s) == (5, 1.0)
    target = tmp_path / "SAM Daybook"
    install.install(payload, target, **quiet)
    replace, refused = refuse_renames_from(beside(target, ".new"), times=2)
    monkeypatch.setattr(os, "replace", replace)
    waits = []
    monkeypatch.setattr(install, "RENAME_WAIT_S", 0.25)
    monkeypatch.setattr(time, "sleep", waits.append)
    (payload / "web" / "index.html").write_text("the new page", encoding="utf-8")
    install.install(payload, target, **quiet)
    assert len(refused) == 2 and waits == [0.25, 0.25]
    assert (target / "web" / "index.html").read_text(encoding="utf-8") == "the new page"
    assert not beside(target, ".new").exists() and not beside(target, ".old").exists()


def test_leftovers_of_a_set_up_that_stopped_part_way_are_cleared(payload, tmp_path):
    """What a Set up cut short leaves: <target>.new with the mark it puts in a copy it is still making, and
    <target>.old, the copy it was replacing, that could not be removed. Read-only files, as robocopy can leave."""
    target = tmp_path / "SAM Daybook"
    install.install(payload, target, **quiet)
    for suffix, rels in ((".new", (install.SETUP_MARK, "daybook/partial.py")),
                         (".old", ("daybook/__init__.py", "daybook/partial.py"))):
        for rel in rels:
            part = beside(target, suffix) / rel
            part.parent.mkdir(parents=True, exist_ok=True)
            part.write_text("cut short", encoding="utf-8")
            os.chmod(part, stat.S_IREAD)
    install.install(payload, target, **quiet)
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith("SAM Daybook")) == ["SAM Daybook"]
    assert tree(target) == tree(payload)


def copy_with_notes(folder: Path) -> Path:
    """A copy of SAM Daybook from before installs: it keeps its notes and daily backups in its own data folder."""
    for rel, data in (("daybook/__init__.py", b"# an older copy\n"), ("data/daybook.db", b"the notes"),
                      ("data/backups/daybook_2026-11-06.db", b"a daily backup")):
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_bytes(data)
    return folder


@pytest.mark.parametrize("suffix", [".old", ".new"])
@pytest.mark.parametrize("installed", [False, True], ids=["no_target", "beside_an_installed_copy"])
def test_a_folder_with_notes_beside_the_target_is_never_deleted(payload, tmp_path, suffix, installed):
    """Set up deletes <target>.new and <target>.old only when it made them. A copy with notes inside renamed to that
    name (the natural way to keep it after "it has a data folder with notes in it") is refused and left as it was,
    notes and daily backups included, and so is the installed copy beside it."""
    target = tmp_path / "SAM Daybook"
    if installed:
        install.install(payload, target, **quiet)
    aside = copy_with_notes(beside(target, suffix))
    before, target_before = tree(aside), (tree(target) if installed else None)
    with pytest.raises(install.InstallError) as refused:
        install.install(payload, target, **quiet)
    assert str(refused.value) == install.BAD_TARGET.format(target=target,
                                                           reason=f"next to {aside}, a folder with notes in it")
    assert tree(aside) == before
    assert target.exists() == installed and (tree(target) if installed else None) == target_before
    assert not beside(target, ".new" if suffix == ".old" else ".old").exists()


def test_a_folder_beside_the_target_that_set_up_did_not_make_is_kept(payload, tmp_path):
    """A folder of the user's own, a developer's checkout or a file under a name Set up uses beside its target:
    Set up refuses before it writes anything, and leaves it as it was."""
    target = tmp_path / "SAM Daybook"
    install.install(payload, target, **quiet)
    installed = tree(target)
    old, new = beside(target, ".old"), beside(target, ".new")
    old.mkdir()
    (old / "plan.docx").write_bytes(b"the user's own file")
    checkout = {"daybook/__init__.py": b"# a developer's copy\n", ".git/HEAD": b"ref: refs/heads/main\n",
                "docs/plan.md": b"# notes\n"}
    cases = ((old, f"next to {old}, a folder Set up did not make"),
             (new, f"next to {new}, a file Set up did not make"),
             (old, f"next to {old}, a folder Set up did not make"))
    for number, (aside, reason) in enumerate(cases):
        if number == 1:
            shutil.rmtree(old)
            new.write_bytes(b"a file of the user's own")
        if number == 2:
            new.unlink()
            for rel, data in checkout.items():
                (old / rel).parent.mkdir(parents=True, exist_ok=True)
                (old / rel).write_bytes(data)
        before = tree(aside) if aside.is_dir() else aside.read_bytes()
        with pytest.raises(install.InstallError) as refused:
            install.install(payload, target, **quiet)
        assert str(refused.value) == install.BAD_TARGET.format(target=target, reason=reason), number
        assert (tree(aside) if aside.is_dir() else aside.read_bytes()) == before
        assert tree(target) == installed


def test_a_set_up_cut_short_leaves_its_mark_and_the_next_one_clears_it(payload, tmp_path, monkeypatch):
    """Set up marks <target>.new before it copies into it, so a copy cut short (the window closed, the PC went to
    sleep) is known as Set up's on the next run although it has no daybook folder yet. The mark never reaches the
    installed copy."""
    target, new = tmp_path / "SAM Daybook", beside(tmp_path / "SAM Daybook", ".new")
    real_copytree, real_clear = shutil.copytree, install._clear

    def cut_short(source, dest, **kwargs):
        (Path(dest) / "web").mkdir()
        (Path(dest) / "web" / "index.html").write_text("half a copy", encoding="utf-8")
        raise KeyboardInterrupt                                          # the window was closed

    monkeypatch.setattr(shutil, "copytree", cut_short)
    monkeypatch.setattr(install, "_clear", lambda path: None)            # the process is gone: nothing cleans up
    with pytest.raises(KeyboardInterrupt):
        install.install(payload, target, **quiet)
    assert sorted(p.name for p in new.iterdir()) == [install.SETUP_MARK, "web"] and not target.exists()
    monkeypatch.setattr(shutil, "copytree", real_copytree)
    monkeypatch.setattr(install, "_clear", real_clear)
    install.install(payload, target, **quiet)
    assert tree(target) == tree(payload) and not new.exists()


@pytest.mark.parametrize("suffix", [".new", ".old"])
def test_a_removal_cut_short_by_a_held_file_is_finished_by_the_next_set_up(payload, tmp_path, monkeypatch, suffix):
    """Set up deletes <target>.new after a swap that failed and <target>.old after one that worked. A file held open
    there with no delete sharing (as Python's open() holds it, and a scanner or a viewer can) stops that removal part
    way, after daybook\\__init__.py is gone. What is left is still known as Set up's, so the next Set up removes it
    and installs, instead of refusing it as a folder Set up did not make. A folder of the user's own under that name
    is still refused and kept."""
    target, aside = tmp_path / "SAM Daybook", beside(tmp_path / "SAM Daybook", suffix)
    install.install(payload, target, **quiet)
    installed, handles = tree(target), []
    if suffix == ".new":                                 # held once the copy is made: the swap fails, then the removal
        name, real = "strip_web_marks", install.strip_web_marks

        def hold(folder):
            count = real(folder)
            handles.append(open(Path(folder) / "runtime" / "pythonw.exe", "rb"))
            return count
    else:                                                # held once the installed copy is moved aside: its removal
        name, real = "_rename", install._rename

        def hold(src, dst):
            real(src, dst)
            if Path(dst) == aside:
                handles.append(open(aside / "runtime" / "pythonw.exe", "rb"))

    monkeypatch.setattr(install, name, hold)
    try:
        if suffix == ".new":
            with pytest.raises(install.InstallError) as failed:
                install.install(payload, target, **quiet)
            assert str(failed.value) == install.FAILED.format(
                reason=f"Windows did not let Set up replace {target} (Access is denied)")
            assert tree(target) == installed
        else:
            install.install(payload, target, **quiet)
            assert tree(target) == tree(payload)
        assert (aside / "runtime" / "pythonw.exe").is_file() and not (aside / "daybook" / "__init__.py").exists()
    finally:
        for handle in handles:
            handle.close()
    monkeypatch.setattr(install, name, real)
    install.install(payload, target, **quiet)                            # nothing is held now
    assert tree(target) == tree(payload)
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith("SAM Daybook")) == ["SAM Daybook"]
    aside.mkdir()
    (aside / "plan.docx").write_bytes(b"the user's own file")
    with pytest.raises(install.InstallError) as refused:
        install.install(payload, target, **quiet)
    assert str(refused.value) == install.BAD_TARGET.format(target=target,
                                                           reason=f"next to {aside}, a folder Set up did not make")
    assert tree(aside) == {"plan.docx": b"the user's own file"} and tree(target) == tree(payload)


def test_set_up_never_copies_notes_logs_or_a_developers_files(payload, tmp_path):
    """A drive folder that carries notes or logs (a hand-made drive, or a copy that kept its notes inside) or a
    developer's files: the installed copy gets the app only, so it keeps its notes in LOCALAPPDATA like any other
    and the next Set up can replace it. Only names at the top of the folder are left out, in any case."""
    extra = {"data/daybook.db": b"someone's notes", "Logs/app.log": b"a log", "_acceptance/data/daybook.db": b"x",
             ".git/HEAD": b"ref", ".venv/pyvenv.cfg": b"home", ".claude/settings.json": b"{}", "tests/test_x.py": b"",
             "scripts/x.py": b"", "docs/plan.md": b"", "web/data/kept.json": b"{}"}
    app_files = tree(payload)
    for rel, data in extra.items():
        (payload / rel).parent.mkdir(parents=True, exist_ok=True)
        (payload / rel).write_bytes(data)
    before = tree(payload)
    target = install.default_target()
    result = install.install(payload, target, **quiet)
    assert tree(target) == {**app_files, "web/data/kept.json": b"{}"} and result["files"] == len(app_files) + 1
    assert places.data_dirs(target)[0] == places.local_app_data() / "SAM Daybook" / "data"
    assert tree(payload) == before                                       # the folder it copies from is not changed
    install.install(payload, target, **quiet)                            # and the next Set up replaces it as usual
    assert tree(target) == {**app_files, "web/data/kept.json": b"{}"}


@pytest.mark.parametrize("entry", [".git", ".venv", ".claude", "_acceptance", "tests", "scripts", "docs"])
def test_a_developers_checkout_is_never_replaced(payload, tmp_path, entry):
    """A checkout has daybook\\__init__.py like a copy of SAM Daybook, plus files no installed copy has (.git, the
    acceptance notes in _acceptance, tests, docs): Set up would replace it whole, so it is refused."""
    target = tmp_path / "sam-daybook-dev"
    for rel in ("daybook/__init__.py", "README.md", f"{entry}/kept.txt"):
        (target / rel).parent.mkdir(parents=True, exist_ok=True)
        (target / rel).write_bytes(b"a developer's file")
    before = tree(target)
    with pytest.raises(install.InstallError) as refused:
        install.install(payload, target, **quiet)
    assert str(refused.value) == install.BAD_TARGET.format(target=target, reason="a folder with other files in it")
    assert tree(target) == before and not beside(target, ".new").exists()


def make_junction(link: Path, to: Path) -> None:
    """A directory junction (no admin rights needed), as a user or a tool can make with mklink /J."""
    import _winapi
    _winapi.CreateJunction(str(to), str(link))


def test_a_link_is_never_the_target_or_beside_it(payload, tmp_path):
    """A junction in place of the target, or of <target>.new or <target>.old: Set up refuses before it writes
    anything, so it never installs into, renames or deletes through a link, and the folder it points at is kept."""
    outside = tmp_path / "Elsewhere" / "SAM Daybook"
    for rel in ("daybook/__init__.py", "keep.txt"):
        (outside / rel).parent.mkdir(parents=True, exist_ok=True)
        (outside / rel).write_bytes(b"kept")
    before = tree(outside)
    target = tmp_path / "Programs" / "SAM Daybook"
    target.parent.mkdir()
    links = ((target, "a link to another folder"),
             (beside(target, ".new"), f"next to {beside(target, '.new')}, a link to another folder"),
             (beside(target, ".old"), f"next to {beside(target, '.old')}, a link to another folder"))
    try:
        for link, reason in links:
            make_junction(link, outside)
            with pytest.raises(install.InstallError) as refused:
                install.install(payload, target, **quiet)
            assert str(refused.value) == install.BAD_TARGET.format(target=target, reason=reason)
            assert [p.name for p in target.parent.iterdir()] == [link.name] and os.path.isjunction(link)
            os.rmdir(link)                                               # the link only
            assert tree(outside) == before
    finally:
        for link, _reason in links:
            if os.path.isjunction(link):
                os.rmdir(link)
    assert tree(outside) == before


def test_a_link_left_to_remove_is_an_error_not_a_success(tmp_path):
    """shutil.rmtree never follows a link: Set up then says it could not remove it, instead of going on as if it
    were gone (a later rename would fail with an unrelated reason)."""
    outside = tmp_path / "Elsewhere"
    outside.mkdir()
    (outside / "keep.txt").write_bytes(b"kept")
    link = tmp_path / "SAM Daybook.old"
    make_junction(link, outside)
    try:
        with pytest.raises(OSError):
            install._remove(link)
        assert os.path.isjunction(link) and tree(outside) == {"keep.txt": b"kept"}
    finally:
        os.rmdir(link)


def test_a_copy_that_does_not_start_never_replaces_the_installed_one(payload, tmp_path, monkeypatch):
    target = tmp_path / "SAM Daybook"
    install.install(payload, target, **quiet)
    before, runs, answer = tree(target), [], {"code": 1}

    def run(args, **kwargs):
        runs.append(args)
        err = "Traceback (most recent call last):\n  ...\nModuleNotFoundError: No module named 'fastapi'\n"
        return subprocess.CompletedProcess(args, answer["code"], "", err if answer["code"] else "")

    monkeypatch.setattr(subprocess, "run", run)
    (payload / "web" / "index.html").write_text("the new page", encoding="utf-8")
    with pytest.raises(install.InstallError) as failed:
        install.install(payload, target, verify=True, start=False, make_shortcuts=False)
    assert str(failed.value) == install.FAILED.format(
        reason="the copy on this PC did not start (ModuleNotFoundError: No module named 'fastapi')")
    assert runs == [[str(beside(target, ".new") / "runtime" / "python.exe"), "-c", "import daybook, fastapi, sqlite3"]]
    assert tree(target) == before and not beside(target, ".new").exists() and not beside(target, ".old").exists()
    answer["code"] = 0                                                   # the check passes: the new copy goes in
    install.install(payload, target, verify=True, start=False, make_shortcuts=False)
    assert tree(target) == tree(payload) and len(runs) == 2


def test_strip_web_marks_clears_read_only_files_and_folders(tmp_path, monkeypatch):
    folder = tmp_path / "copy"
    exe = folder / "runtime" / "python.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"x")
    (folder / "plain.txt").write_text("no mark", encoding="utf-8")
    for path in (exe, exe.parent):
        mark(path)
        os.chmod(path, stat.S_IREAD)
    try:
        assert install.strip_web_marks(folder) == 2
        assert not has_stream(exe) and not has_stream(exe.parent) and exe.read_bytes() == b"x"
        assert not os.access(exe, os.W_OK)                               # still read-only
        assert install.strip_web_marks(folder) == 0
        mark(folder / "plain.txt")
        real_remove = os.remove

        def no_streams(path, *args, **kwargs):                           # FAT and exFAT drives have no streams
            if str(path).endswith(":Zone.Identifier"):
                raise OSError(22, "The filename, directory name, or volume label syntax is incorrect", str(path), 123)
            return real_remove(path, *args, **kwargs)

        monkeypatch.setattr(os, "remove", no_streams)
        assert install.strip_web_marks(folder) == 0
    finally:
        for path in (exe, exe.parent):
            os.chmod(path, stat.S_IWRITE)


# ---------------------------------------------------------------------------
# shortcuts and the start
# ---------------------------------------------------------------------------

def test_an_existing_shortcut_to_another_copy_is_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(shortcuts, "read_shortcut", lambda p: {"TargetPath": r"C:\dev\.venv\Scripts\pythonw.exe"})
    (tmp_path / "SAM Daybook.lnk").touch()
    assert install.desktop_shortcut_name(tmp_path, tmp_path / "pythonw.exe") == "SAM Daybook (installed).lnk"


def test_a_shortcut_to_this_copy_keeps_its_name(tmp_path, monkeypatch):
    pythonw = tmp_path / "SAM Daybook" / "runtime" / "pythonw.exe"
    assert install.desktop_shortcut_name(tmp_path, pythonw) == "SAM Daybook.lnk"            # none there yet
    (tmp_path / "SAM Daybook.lnk").touch()
    monkeypatch.setattr(shortcuts, "read_shortcut", lambda p: {"TargetPath": str(pythonw).upper()})
    assert install.desktop_shortcut_name(tmp_path, pythonw) == "SAM Daybook.lnk"            # this copy's: replaced

    def unreadable(path):
        raise OSError("PowerShell failed with exit code 1")

    monkeypatch.setattr(shortcuts, "read_shortcut", unreadable)                              # kept, to be safe
    assert install.desktop_shortcut_name(tmp_path, pythonw) == "SAM Daybook (installed).lnk"


def test_set_up_adds_desktop_and_start_menu_icons_for_the_runtime(payload, sandbox):
    """Real shortcuts, written by PowerShell into the sandbox's folders and read back. A second Set up finds its own
    icons and replaces them, so no second icon appears."""
    target = install.default_target()
    made = install.install(payload, target, verify=False, start=False)["shortcuts"]
    assert made == {"desktop": str(sandbox.desktop / "SAM Daybook.lnk"),
                    "start_menu": str(sandbox.programs / "SAM Daybook.lnk")}
    for lnk in made.values():
        info = shortcuts.read_shortcut(lnk)
        assert norm(info["TargetPath"]) == norm(target / "runtime" / "pythonw.exe")
        assert info["Arguments"] == "-m daybook" and norm(info["WorkingDirectory"]) == norm(target)
        assert norm(info["IconLocation"]) == norm(f"{target / 'web' / 'icons' / 'daybook.ico'},0")
        assert info["Description"] == "SAM Daybook"
    assert install.install(payload, target, verify=False, start=False)["shortcuts"] == made
    assert [p.name for p in sandbox.desktop.iterdir()] == [p.name for p in sandbox.programs.iterdir()] == \
        ["SAM Daybook.lnk"]


def test_set_up_finishes_when_windows_refuses_the_desktop_icon(payload, sandbox, monkeypatch, capsys):
    made = []

    def create(lnk, *args):
        if Path(lnk).parent == sandbox.desktop:
            raise OSError("PowerShell failed with exit code 1: Access is denied")
        made.append(Path(lnk))
        return Path(lnk)

    monkeypatch.setattr(shortcuts, "create_shortcut", create)
    monkeypatch.setattr(install, "check_copy", lambda folder: None)
    target = install.default_target()
    assert install.main(["--source", str(payload)]) == 0
    assert capsys.readouterr().out.strip() == f"{install.NO_SHORTCUTS.format(target=target)} {install.PRESS_ANY_KEY}"
    assert made == [sandbox.programs / "SAM Daybook.lnk"]                # the Start menu icon is still made
    assert sandbox.started == [target] and (target / "runtime" / "pythonw.exe").is_file()


def test_set_up_ends_by_saying_the_files_it_ran_from_are_no_longer_needed():
    """a colleague may run Set up from the folder a downloaded .zip was extracted to, so its last line says
    the files it ran from are no longer needed, where it said the drive could be removed."""
    assert (install.DONE, install.DONE_NOT_STARTED, install.NO_SHORTCUTS) == (DONE, DONE_NOT_STARTED, NO_SHORTCUTS)
    target = Path("C:/Users/Pat Lee/AppData/Local/Programs/SAM Daybook")
    result = {"target": str(target), "shortcuts": {"desktop": None}, "started": False}
    assert install.finished(result, True) == f"{NO_SHORTCUTS.format(target=target)} Press any key to close this window."
    assert install.finished(result, False) == DONE_NOT_STARTED.format(target=target)
    assert install.finished(dict(result, started=True), False) == DONE.format(target=target)


def test_no_sentence_set_up_shows_names_a_drive():
    """Set up's own sentences (the .cmd's echo lines) and the installer's closing lines say nothing of a drive: Set up
    runs from a drive or from a folder extracted from a .zip."""
    echoed = [line for line in set_up_text().split("\r\n") if line.startswith("echo ")]
    assert len(echoed) == 5 and [line for line in echoed if "drive" in line.lower()] == []
    assert [text for text in (install.DONE, install.DONE_NOT_STARTED, install.NO_SHORTCUTS) if "drive" in text] == []


def test_set_up_starts_the_installed_copy(payload, sandbox, monkeypatch, capsys):
    checked = []
    monkeypatch.setattr(install, "check_copy", checked.append)
    target = install.default_target()
    assert install.main(["--source", str(payload), "--no-shortcuts"]) == 0
    assert checked == [beside(target, ".new")] and sandbox.started == [target]
    assert capsys.readouterr().out.strip() == install.DONE.format(target=target)

    def blocked(folder):
        raise OSError("This program is blocked by group policy")

    monkeypatch.setattr(install, "start_app", blocked)                   # set up all the same; it just did not start
    assert install.main(["--source", str(payload), "--no-shortcuts"]) == 0
    assert capsys.readouterr().out.strip() == install.DONE_NOT_STARTED.format(target=target)


def test_start_app_runs_pythonw_as_the_desktop_icon_does(tmp_path, monkeypatch, sandbox):
    """Detached, in the app folder, and with no standard handles: pythonw then has no stdout, so the launcher knows
    there is no console and shows any problem in a message box. Popen is a stand-in: nothing starts."""
    calls = []

    class FakePopen:
        def __init__(self, args, **kwargs):
            calls.append((args, kwargs))

    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    sandbox.real.start_app(tmp_path / "SAM Daybook")
    (args, kwargs), = calls
    assert args == [str(tmp_path / "SAM Daybook" / "runtime" / "pythonw.exe"), "-m", "daybook"]
    assert kwargs["cwd"] == str(tmp_path / "SAM Daybook")
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    assert kwargs["creationflags"] & flags == flags
    assert all(kwargs.get(name) is None for name in ("stdin", "stdout", "stderr"))


# ---------------------------------------------------------------------------
# main()
# ---------------------------------------------------------------------------

def test_main_installs_into_local_app_data_by_default(payload, sandbox, monkeypatch, capsys):
    monkeypatch.setattr(install, "check_copy", lambda folder: None)
    target = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "SAM Daybook"
    assert install.default_target() == target
    assert install.main(["--source", str(payload), "--no-shortcuts", "--no-start"]) == 0
    assert capsys.readouterr().out.strip() == install.DONE_NOT_STARTED.format(target=target)
    assert tree(target) == tree(payload) and sandbox.started == []
    assert list(sandbox.desktop.iterdir()) == [] and list(sandbox.programs.iterdir()) == []


def test_main_prints_one_sentence_and_exits_1_when_set_up_refuses(payload, tmp_path, monkeypatch, capsys):
    target = tmp_path / "SAM Daybook"
    (target / "data").mkdir(parents=True)
    assert install.main(["--source", str(payload), "--target", str(target), "--no-start"]) == 1
    assert capsys.readouterr().out.strip() == install.KEEPS_NOTES.format(target=target)

    def broken(*args, **kwargs):
        raise RuntimeError("something nobody planned for")

    monkeypatch.setattr(install, "install", broken)
    assert install.main(["--source", str(payload)]) == 1
    assert capsys.readouterr().out.strip() == install.FAILED.format(reason="something nobody planned for")


# ---------------------------------------------------------------------------
# usb\Set up SAM Daybook.cmd and usb\Start here.txt
# ---------------------------------------------------------------------------

def set_up_text() -> str:
    """Set up SAM Daybook.cmd as checked out: ASCII with CRLF line ends only."""
    text = SET_UP_CMD.read_bytes().decode("ascii")
    assert "\r\n" in text and "\n" not in text.replace("\r\n", "") and "\r" not in text.replace("\r\n", "")
    return text


def echoing(text: str) -> str:
    """The .cmd with its installer line turned into a listing of the copy and an echo of that line, so the stand-in
    python.exe never runs (dir also leaves errorlevel 0, as a working installer does)."""
    assert text.count(INSTALLER) == 1
    return text.replace(INSTALLER, f'dir /b /s /a-d "{SETUP}"\r\necho {INSTALLER}')


def defanged(text: str) -> str:
    """The .cmd with every line that copies, runs or deletes something turned into an echo."""
    rmdir, rmdir_runtime = f'rmdir /s /q "{SETUP}"', f'rmdir /s /q "{SETUP}\\runtime"'
    assert text.count(ROBOCOPY) == 1 and text.count(rmdir) == 2 and text.count(rmdir_runtime) == 2
    return (echoing(text).replace(ROBOCOPY, f"echo {ROBOCOPY}").replace(rmdir, f"echo {rmdir}")
            .replace(rmdir_runtime, f"echo {rmdir_runtime}"))


def stand_in_drive(root: Path, cmd_text: str) -> Path:
    """A drive as Set up finds it: the .cmd (cmd_text) beside a SAM Daybook folder with the code, the page and
    runtime\\python.exe as a stub that the .cmd copies here never run."""
    app = root / "SAM Daybook"
    for rel in ("daybook/__init__.py", "daybook/install.py", "web/index.html", "runtime/python.exe",
                "runtime/pythonw.exe"):
        (app / rel).parent.mkdir(parents=True, exist_ok=True)
        (app / rel).write_bytes(b"a stand-in")
    (root / SET_UP_CMD.name).write_bytes(cmd_text.encode("ascii"))
    return root / SET_UP_CMD.name


def run_cmd(cmd: Path, local_app_data: Optional[Path], args: str = "", timeout: float = 120):
    """cmd.exe runs the .cmd as a double-click does (its path quoted whole, Enter for its pause, no window), from the
    temp folder, with LOCALAPPDATA at a temp folder, or not set at all."""
    # a double-click carries none of a developer's Python settings: PYTHONIOENCODING or PYTHONUTF8 would change how the
    # installer writes to this pipe (a runtime with a ._pth file still reads them), and the output would not match
    env = {k: v for k, v in os.environ.items() if k.upper() != "LOCALAPPDATA" and not k.upper().startswith("PYTHON")}
    if local_app_data is not None:
        assert Path(local_app_data).resolve().is_relative_to(Path(tempfile.gettempdir()).resolve())
        env["LOCALAPPDATA"] = str(local_app_data)
    return subprocess.run(f'cmd /d /s /c ""{cmd}" {args}"', input="\n", capture_output=True, text=True,
                          timeout=timeout, cwd=tempfile.gettempdir(), env=env,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def test_set_up_cmd_copies_first_and_runs_nothing_from_the_drive():
    text = (ROOT / "usb" / "Set up SAM Daybook.cmd").read_text("ascii")
    setup = "%LOCALAPPDATA%\\Programs\\SAM Daybook.setup"
    assert f'"{setup}\\runtime\\python.exe" -m daybook.install --source "{setup}" %*' in text
    assert text.index("robocopy") < text.index("-m daybook.install") < text.index(f'rmdir /s /q "{setup}"') < text.index("pause")
    assert '"%~dp0SAM Daybook\\runtime\\python.exe" -m' not in text


def test_set_up_cmd_uses_windows_robocopy_and_says_each_outcome():
    """robocopy by its full path, so a robocopy file on the drive (the folder a double-click starts in) never runs;
    the plan's flags; no cd; each outcome in one sentence, followed by a pause."""
    text = set_up_text()
    assert (f'{ROBOCOPY} "%~dp0SAM Daybook" "{SETUP}" /MIR /R:2 /W:1 /NJH /NJS /NP /NFL /NDL\r\n'
            'set "DAYBOOK_CODE=%errorlevel%"\r\nif %DAYBOOK_CODE% GEQ 8 goto copy_failed\r\n') in text
    assert text.count("robocopy.exe") == 1 and "cd /d" not in text
    assert text.index(f"echo {SETTING_UP}") < text.index(ROBOCOPY)
    for sentence in (COPY_FAILED.format(code="%DAYBOOK_CODE%"), NO_APP_FOLDER, NO_LOCAL_APP_DATA):
        assert f"echo {sentence}\r\n" in text
    assert 'if "%LOCALAPPDATA%"=="" goto ' in text and 'if not exist "%LOCALAPPDATA%\\" goto ' in text
    assert text.index('if "%LOCALAPPDATA%"==""') < text.index(ROBOCOPY)
    assert text.index('if not exist "%~dp0SAM Daybook\\runtime\\python.exe"') < text.index(ROBOCOPY)


def test_the_drive_files_are_ascii_with_crlf_line_ends():
    """What bundle_check's eol rule needs, and what Notepad and cmd.exe read on any PC (.gitattributes keeps it so in
    every checkout)."""
    set_up_text()
    text = START_HERE.read_bytes().decode("ascii")
    assert "\r\n" in text and "\n" not in text.replace("\r\n", "") and "\r" not in text.replace("\r\n", "")
    assert "Set up SAM Daybook" in text and "%LOCALAPPDATA%\\SAM Daybook" in text and len(text.split()) <= 400


def test_set_up_cmd_copies_the_drive_folder_to_this_pc_first(tmp_path):
    """The real robocopy, from a stand-in drive to a temp LOCALAPPDATA; the installer line only echoes. The arguments
    reach the installer, the .setup copy is removed afterwards, and nothing is written to the drive."""
    cmd = stand_in_drive(tmp_path / "Drive E (USB)", echoing(set_up_text()))
    lad = tmp_path / "Local App Data"
    lad.mkdir()
    on_drive = snapshot(cmd.parent)
    done = run_cmd(cmd, lad, "--no-shortcuts --no-start")
    setup = lad / "Programs" / "SAM Daybook.setup"
    assert done.returncode == 0, done.stdout + done.stderr
    lines = [line for line in done.stdout.splitlines() if line.strip()]
    assert lines[0] == SETTING_UP
    copied = sorted(Path(line).relative_to(setup).as_posix() for line in lines[1:-1])
    assert copied == sorted(p.relative_to(cmd.parent / "SAM Daybook").as_posix()
                            for p in (cmd.parent / "SAM Daybook").rglob("*") if p.is_file())
    assert lines[-1] == f'"{setup}\\runtime\\python.exe" -m daybook.install --source "{setup}" --no-shortcuts --no-start'
    assert not setup.exists() and [p.name for p in lad.iterdir()] == ["Programs"]
    assert snapshot(cmd.parent) == on_drive


def test_set_up_cmd_removes_its_copy_and_passes_on_a_refusal(tmp_path):
    """When the installer refuses (exit code 1 or more), the .setup copy still goes, the window waits with the usual
    prompt (the installer's sentence has none), and the exit code is the installer's. A child cmd stands in for the
    installer: it exits with 3 and starts nothing."""
    text = set_up_text()
    line = f'{INSTALLER} --source "{SETUP}" %*'
    assert text.count(line) == 1
    cmd = stand_in_drive(tmp_path / "Drive E", text.replace(line, "cmd /d /c exit 3"))
    lad = tmp_path / "Local App Data"
    lad.mkdir()
    done = run_cmd(cmd, lad)
    assert done.returncode == 3, done.stdout + done.stderr
    assert "Press any key to continue" in done.stdout
    assert not (lad / "Programs" / "SAM Daybook.setup").exists()


def test_set_up_cmd_stops_when_the_copy_fails(tmp_path):
    cmd = stand_in_drive(tmp_path / "Drive E", echoing(set_up_text()))
    lad = tmp_path / "Local App Data"
    (lad / "Programs").mkdir(parents=True)
    (lad / "Programs" / "SAM Daybook.setup").write_text("a file where the copy goes", encoding="utf-8")
    done = run_cmd(cmd, lad)
    assert done.returncode == 1, done.stdout + done.stderr
    code = int(re.search(r"robocopy error (\d+)\)", done.stdout).group(1))
    assert code >= 8 and COPY_FAILED.format(code=code) in done.stdout
    assert "daybook.install" not in done.stdout                         # the installer line was never reached
    assert (lad / "Programs" / "SAM Daybook.setup").read_text(encoding="utf-8") == "a file where the copy goes"


def test_set_up_cmd_refuses_without_local_app_data_or_the_app_folder(tmp_path):
    """Without LOCALAPPDATA, its paths would point at the root of the current drive, so the .cmd stops before
    anything is copied; so it does when the SAM Daybook folder beside it is missing. The copy run here echoes every
    copy, start and delete, so even a broken check would change nothing."""
    cmd = stand_in_drive(tmp_path / "Drive E", defanged(set_up_text()))
    for lad in (None, tmp_path / "missing"):
        done = run_cmd(cmd, lad)
        assert done.returncode == 1 and NO_LOCAL_APP_DATA in done.stdout, done.stdout + done.stderr
        assert "robocopy" not in done.stdout and NO_APP_FOLDER not in done.stdout
    lad = tmp_path / "Local App Data"
    lad.mkdir()
    (cmd.parent / "SAM Daybook" / "runtime" / "python.exe").unlink()
    done = run_cmd(cmd, lad)
    assert done.returncode == 1 and NO_APP_FOLDER in done.stdout, done.stdout + done.stderr
    assert "robocopy" not in done.stdout and list(lad.iterdir()) == []


@pytest.mark.parametrize("planted", ["own_folder", "copy_with_notes", "link"])
def test_set_up_cmd_keeps_a_setup_folder_it_did_not_make(tmp_path, planted):
    """robocopy /MIR makes %LOCALAPPDATA%\\Programs\\SAM Daybook.setup a copy of the drive folder, deleting anything
    else in it, and the .cmd deletes that folder at the end. So one that is there already must be what an earlier
    Set up left: the installer in it, no data folder, not a link. A folder of the user's own, a copy that keeps its
    notes, or a junction (robocopy would empty the folder it points at) is kept: one sentence in the form of the
    installer's refusals, the usual pause, exit code 1, nothing copied. The real robocopy runs; the installer line
    only echoes. LOCALAPPDATA holds &, ( ) and !, which the sentence prints as they are."""
    cmd = stand_in_drive(tmp_path / "Drive E", echoing(set_up_text()))
    lad = tmp_path / "Lee & Ann (x!)" / "Local"
    setup = lad / "Programs" / "SAM Daybook.setup"
    kept = tmp_path / "Elsewhere" if planted == "link" else setup
    files = {"own_folder": {"My notes.txt": b"the user's own file"},
             "copy_with_notes": {"daybook/install.py": b"# an older copy\n", "data/daybook.db": b"the notes"},
             "link": {"daybook/install.py": b"# a copy elsewhere\n", "My notes.txt": b"the user's own file"}}[planted]
    why = {"own_folder": "a folder Set up did not make", "copy_with_notes": "a folder with notes in it",
           "link": "a link to another folder"}[planted]
    for rel, data in files.items():
        (kept / rel).parent.mkdir(parents=True, exist_ok=True)
        (kept / rel).write_bytes(data)
    try:
        if planted == "link":
            setup.parent.mkdir(parents=True)
            make_junction(setup, kept)
        before = snapshot(kept)
        done = run_cmd(cmd, lad, "--no-shortcuts --no-start")
        lines = [line for line in done.stdout.splitlines() if line.strip()]
        sentence = install.BAD_TARGET.format(target=lad / "Programs" / "SAM Daybook", reason=f"next to {setup}, {why}")
        assert done.returncode == 1, done.stdout + done.stderr
        assert lines[:2] == [SETTING_UP, sentence], done.stdout + done.stderr
        assert len(lines) == 3 and lines[2].startswith("Press any key to continue")    # no robocopy, no installer
        assert snapshot(kept) == before and tree(kept) == files
        assert [p.name for p in (lad / "Programs").iterdir()] == ["SAM Daybook.setup"]
        assert os.path.isjunction(setup) == (planted == "link")
    finally:
        if os.path.isjunction(setup):
            os.rmdir(setup)                                              # the link only


def test_set_up_cmd_mirrors_over_a_setup_folder_an_earlier_set_up_left(tmp_path):
    """A Set up cut short (the window closed) leaves its .setup copy: the installer, part of the runtime, a file this
    drive no longer has. The .cmd goes on: robocopy makes it a copy of this drive folder again, the installer runs
    from it, and it is deleted at the end."""
    cmd = stand_in_drive(tmp_path / "Drive E", echoing(set_up_text()))
    lad = tmp_path / "Local App Data"
    setup = lad / "Programs" / "SAM Daybook.setup"
    for rel in ("daybook/install.py", "daybook/gone_since.py", "runtime/python.exe"):
        (setup / rel).parent.mkdir(parents=True, exist_ok=True)
        (setup / rel).write_bytes(b"left by an earlier Set up")
    done = run_cmd(cmd, lad, "--no-shortcuts --no-start")
    assert done.returncode == 0, done.stdout + done.stderr
    lines = [line for line in done.stdout.splitlines() if line.strip()]
    listed = sorted(Path(line).relative_to(setup).as_posix() for line in lines if line.startswith(str(setup)))
    assert listed == sorted(p.relative_to(cmd.parent / "SAM Daybook").as_posix()
                            for p in (cmd.parent / "SAM Daybook").rglob("*") if p.is_file())
    installer = f'"{setup}\\runtime\\python.exe" -m daybook.install --source "{setup}"'
    assert lines[0] == SETTING_UP and lines[-1] == f"{installer} --no-shortcuts --no-start"
    assert not setup.exists() and [p.name for p in lad.iterdir()] == ["Programs"]


def test_a_setup_folder_whose_removal_is_cut_short_still_has_its_installer(tmp_path):
    """The .cmd removes its .setup copy right after the installer's last line, so the window can be closed, or a
    file in it still held open, part way. runtime\\ goes first and the rest only once it is gone, so what is left
    still holds daybook\\install.py, and the next Set up goes on instead of refusing it as a folder Set up did not
    make. Here a file held open in runtime\\ (Python's open() shares no delete) stops the removal: robocopy leaves it
    alone, as it is the same as the drive's."""
    cmd = stand_in_drive(tmp_path / "Drive E", echoing(set_up_text()))
    lad = tmp_path / "Local App Data"
    setup = lad / "Programs" / "SAM Daybook.setup"
    (setup / "daybook").mkdir(parents=True)
    (setup / "daybook" / "install.py").write_bytes(b"left by an earlier Set up")
    (setup / "runtime").mkdir()
    shutil.copy2(cmd.parent / "SAM Daybook" / "runtime" / "pythonw.exe", setup / "runtime")
    with open(setup / "runtime" / "pythonw.exe", "rb"):
        done = run_cmd(cmd, lad, "--no-shortcuts --no-start")
        assert done.returncode == 0, done.stdout + done.stderr
    assert (setup / "daybook" / "install.py").is_file() and (setup / "runtime" / "pythonw.exe").is_file()
    done = run_cmd(cmd, lad, "--no-shortcuts --no-start")                # nothing is held now
    assert done.returncode == 0, done.stdout + done.stderr
    assert not setup.exists() and [p.name for p in lad.iterdir()] == ["Programs"]


# ---------------------------------------------------------------------------
# the real .cmd with a real runtime
# ---------------------------------------------------------------------------

def load_build_runtime():
    spec = importlib.util.spec_from_file_location("build_runtime", ROOT / "scripts" / "build_runtime.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def remove_tree(path: Path) -> None:
    """Delete a folder this test made, clearing read-only marks, with a few tries while antivirus or the indexer
    still holds a file that was just copied."""
    def writable_then_again(func, name, exc):
        os.chmod(name, stat.S_IWRITE)
        func(name)

    for attempt in range(10):
        if not path.exists():
            return
        try:
            shutil.rmtree(path, onexc=writable_then_again)
        except OSError:
            if attempt == 9:
                raise
            time.sleep(0.5)


def test_set_up_installs_a_working_copy_from_a_drive(tmp_path):
    """The real Set up SAM Daybook.cmd, as a recipient runs it but with --no-shortcuts --no-start: a drive folder with
    this repo's code and a runtime built from this PC's Python (about 40 MB), LOCALAPPDATA at a temp folder whose name
    has a space and a non-ASCII letter, an older install to replace, and notes that must stay as they are. robocopy
    copies the drive folder, the installer runs from that copy, checks that the new copy's Python imports daybook,
    fastapi and sqlite3, and swaps it in. Every folder made here is deleted at the end."""
    drive = tmp_path / "Drive E"
    app = drive / "SAM Daybook"
    lad = tmp_path / "L\u00f4cal AppData"
    try:
        app.mkdir(parents=True)
        load_build_runtime().build_runtime(app / "runtime")    # before the code: it refuses a copy of SAM Daybook
        shutil.copy(SET_UP_CMD, drive)
        for part in ("daybook", "web"):
            shutil.copytree(ROOT / part, app / part, ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(ROOT / "Start SAM Daybook.cmd", app)
        target = lad / "Programs" / "SAM Daybook"
        (target / "daybook").mkdir(parents=True)
        (target / "daybook" / "__init__.py").write_text("# the version before\n", encoding="utf-8")
        (target / "old_only.txt").write_text("from the version before", encoding="utf-8")
        data = lad / "SAM Daybook" / "data"
        data.mkdir(parents=True)
        (data / "daybook.db").write_bytes(b"the notes")
        (data / "instance.lock").touch()
        notes, on_drive = snapshot(lad / "SAM Daybook"), snapshot(drive)
        done = run_cmd(drive / SET_UP_CMD.name, lad, "--no-shortcuts --no-start", timeout=300)
        assert done.returncode == 0, done.stdout + done.stderr
        lines = [line for line in done.stdout.splitlines() if line.strip()]
        assert lines == [SETTING_UP, install.DONE_NOT_STARTED.format(target=target)], done.stdout + done.stderr
        for rel in ("runtime/pythonw.exe", "runtime/python312._pth", "daybook/install.py", "web/index.html",
                    "Start SAM Daybook.cmd"):
            assert (target / rel).is_file(), rel
        assert not (target / "old_only.txt").exists()
        assert [p.name for p in (lad / "Programs").iterdir()] == ["SAM Daybook"]     # no .setup, .new or .old
        assert snapshot(lad / "SAM Daybook") == notes and snapshot(drive) == on_drive
    finally:
        for folder in (drive, lad):
            remove_tree(folder)
    assert not drive.exists() and not lad.exists()
