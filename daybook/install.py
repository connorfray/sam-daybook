"""Set up SAM Daybook on this PC with no admin rights (USB or .zip sharing).

    <copy>\\runtime\\python.exe -m daybook.install --source <copy> [--target <folder>] [--no-shortcuts] [--no-start]

Set up SAM Daybook.cmd runs this from the root of the drive, or from the folder a downloaded .zip was extracted to
(Extract All). It first copies the SAM Daybook folder beside it to %LOCALAPPDATA%\\Programs\\SAM Daybook.setup with
robocopy and runs this module from there, so no program runs from the drive or that folder. install() then puts that
copy in %LOCALAPPDATA%\\Programs\\SAM Daybook (default_target):

1. It refuses a target inside OneDrive, on a network drive or on a removable drive (from the path text and the
   drive type, so a missing server never stalls it), the folder it copies from or a folder too close to it, a
   folder that keeps notes in its own data folder (a copy from before installs), a file, a link, or a folder that
   is not a copy of SAM Daybook or is a developer's checkout (the whole target is replaced), and a SAM Daybook that
   is open (its instance lock, tried only when the lock file exists, so nothing is created). <target>.new and
   <target>.old, which Set up deletes, get the same checks: one Set up did not make (a copy with notes renamed to
   that name, a folder of the user's own, a file, a link) is kept, and the target is refused.
2. It copies the source to <target>.new with shutil.copy2, which keeps file times, and leaves out notes, logs and a
   developer's files at the source's top (a hand-made drive), so the installed copy keeps its notes in
   %LOCALAPPDATA%. A mark file in <target>.new while it copies tells a copy cut short from a folder of the user's
   own. On Python 3.12 that copy also carries alternate data streams, so every download mark (a Zone.Identifier
   stream) is then removed there: Windows would otherwise warn before each start from the desktop icon.
3. It checks the copy: <target>.new\\runtime\\python.exe must import daybook, fastapi and sqlite3.
4. It swaps: <target> becomes <target>.old, <target>.new becomes <target>, and <target>.old is removed. Each rename
   is tried 5 times, 1 s apart, because antivirus and the indexer hold new files briefly. When the new folder
   cannot be put in place, the old one goes back and nothing has changed. After any failure <target>.new is
   removed. A folder Set up removes gets the same mark first and loses it last, so when a file held open (or the
   window closed) cuts that short, the next Set up still knows the folder as its own and removes it.
5. It makes the desktop and Start menu icons (never Startup), then starts SAM Daybook, detached.

Notes, logs and backups are never touched: an installed copy keeps them in %LOCALAPPDATA%\\SAM Daybook
(places.data_dirs), outside the folder that is replaced. Every message is one sentence; the .cmd prints its own first line and the robocopy one.
"""
from __future__ import annotations

import argparse
import logging
import os
import shutil
import stat
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from daybook import places, shortcuts
from daybook.__main__ import InstanceLock

log = logging.getLogger("daybook.install")

APP_NAME = places.APP_FOLDER                        # "SAM Daybook"
SHORTCUT = f"{APP_NAME}.lnk"
SHORTCUT_BESIDE_ANOTHER = f"{APP_NAME} (installed).lnk"
LAUNCH_ARGS = "-m daybook"
MARK_STREAM = ":Zone.Identifier"                    # the download mark Windows adds to files from the web
CHECK_CODE = "import daybook, fastapi, sqlite3"
CHECK_TIMEOUT_S = 120
RENAME_TRIES = 5
RENAME_WAIT_S = 1.0
ERROR_INVALID_NAME = 123                            # a name with ":stream" on a drive without streams (FAT, exFAT)
# Tells a folder Set up left behind from one of the user's own, on the next run. It is in <target>.new from before
# the copy starts until the copy is complete (a copy cut short: the window closed, the PC went to sleep), so the copy
# that is swapped in never has it. _remove writes it at the top of a folder before it deletes anything there and
# deletes it last (a removal cut short: a file held open, the window closed).
SETUP_MARK = ".sam-daybook-setup"
# A developer's checkout has these, a copy of SAM Daybook never does (the drive carries the app only): a target that
# has one is refused, since Set up replaces the whole folder, and the source's are not copied.
DEVELOPER_ENTRIES = (".git", ".venv", ".claude", "_acceptance", "tests", "scripts", "docs")
# Left out at the source's top, in any case: notes and logs (an installed copy keeps its own in %LOCALAPPDATA%), and
# a developer's files, which would make the next Set up refuse the installed copy.
NOT_COPIED = frozenset({"data", "logs", *DEVELOPER_ENTRIES})

PRESS_ANY_KEY = "Press any key to close this window."
NOT_NEEDED = "The files you ran Set up from are no longer needed."     # a drive, or a folder extracted from a .zip
DONE = f"SAM Daybook is set up in {{target}}. It is starting now. {NOT_NEEDED} {PRESS_ANY_KEY}"
DONE_NOT_STARTED = f"SAM Daybook is set up in {{target}}. {NOT_NEEDED} {PRESS_ANY_KEY}"
NO_SHORTCUTS = ("SAM Daybook is set up in {target}, but Windows did not allow the desktop icon. Start it with Start "
                f"SAM Daybook in that folder. {NOT_NEEDED}")
APP_OPEN = ("SAM Daybook is open. Quit it (the ... menu at the bottom left, then Quit SAM Daybook), then run Set up "
            "again.")
BAD_TARGET = "Set up will not install into {target}: it is {reason}."
KEEPS_NOTES = "Set up will not replace {target}: it has a data folder with notes in it."
FAILED = "Set up did not finish: {reason}. Your existing copy and your notes were not changed."
MOVED_ASIDE = ("Set up did not finish: Windows did not let Set up put your existing copy back in {target}, so it is "
               "in {old} for now. Your notes were not changed. Run Set up again.")


class InstallError(Exception):
    """Set up refused or failed. The message is the one sentence to show."""


def default_target() -> Path:
    """%LOCALAPPDATA%\\Programs\\SAM Daybook: a folder for programs that needs no admin rights."""
    return places.local_app_data() / "Programs" / APP_NAME


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def _key(path) -> str:
    return os.path.normcase(os.path.abspath(path))


def _within(inner, outer) -> bool:
    """inner is outer or a folder inside it (from the path text)."""
    a, b = _key(inner), _key(outer).rstrip("\\")
    return a == b or a.startswith(b + "\\")


def _why(exc: BaseException) -> str:
    """The short reason a file operation failed, for a Set up sentence."""
    if isinstance(exc, shutil.Error) and exc.args and isinstance(exc.args[0], list) and exc.args[0]:
        return str(exc.args[0][0][-1])                  # (source, destination, reason) of the first failure
    if isinstance(exc, OSError) and exc.strerror:
        return exc.strerror
    return str(exc) or type(exc).__name__


def _again(action: Callable[[], Any]) -> Any:
    """action(), tried RENAME_TRIES times RENAME_WAIT_S apart while Windows refuses it with PermissionError
    (antivirus or the indexer still holds a file that was just copied)."""
    for attempt in range(1, RENAME_TRIES + 1):
        try:
            return action()
        except PermissionError:
            if attempt >= RENAME_TRIES:
                raise
            time.sleep(RENAME_WAIT_S)


def _rename(src: Path, dst: Path) -> None:
    _again(lambda: os.replace(src, dst))


def _remove(path: Path) -> None:
    """Delete a folder (or a file) Set up made, clearing read-only marks, tried like a rename. Raises OSError when
    it is still there afterwards: shutil.rmtree never follows a link (a junction too), and a link it refused is
    reported, not taken for gone.

    A folder gets SETUP_MARK at its top before anything in it is deleted, and the mark goes last. shutil.rmtree takes
    daybook\\__init__.py early, so without it a removal cut short (a file held open in runtime\\, the window closed)
    would leave a folder that the next Set up takes for one it did not make. Nothing is written into a link."""
    def writable_then_again(func, name, exc):
        if isinstance(exc, FileNotFoundError):
            return
        if func not in (os.unlink, os.remove, os.rmdir):
            raise exc                                   # a link rmtree will not follow, or a folder it cannot list
        os.chmod(name, stat.S_IWRITE)
        func(name)

    def remove() -> None:
        if path.is_dir() and not (os.path.islink(path) or os.path.isjunction(path)):
            mark = path / SETUP_MARK
            if not mark.is_file():
                mark.write_text("Set up SAM Daybook is removing this folder.\n", encoding="ascii")
            with os.scandir(path) as entries:
                rest = [entry for entry in entries if entry.name != SETUP_MARK]
            for entry in rest:                          # everything but the mark
                if entry.is_dir(follow_symlinks=False) and not entry.is_junction():
                    shutil.rmtree(entry.path, onexc=writable_then_again)
                else:                                   # a file, or a link in it (only the link goes, as in rmtree)
                    try:
                        os.unlink(entry.path)
                    except OSError as exc:
                        writable_then_again(os.unlink, entry.path, exc)
        if path.is_dir():
            shutil.rmtree(path, onexc=writable_then_again)      # the mark and the folder; a link is refused
        elif os.path.lexists(path):
            os.chmod(path, stat.S_IWRITE)
            path.unlink()
        if os.path.lexists(path):
            raise OSError(f"{path} is still there")

    _again(remove)


def _clear(path: Path) -> None:
    """_remove(path) after a failure; one more failure is logged, not raised over the first."""
    try:
        _remove(path)
    except OSError:
        log.info("could not remove %s", path, exc_info=True)


def _count(folder: Path) -> Tuple[int, int]:
    """(files, bytes) under folder."""
    files = size = 0
    for root, _dirs, names in os.walk(folder):
        for name in names:
            files += 1
            size += os.path.getsize(os.path.join(root, name))
    return files, size


# ---------------------------------------------------------------------------
# download marks
# ---------------------------------------------------------------------------

def _remove_mark(path: str) -> bool:
    """Remove path's Zone.Identifier stream; True when there was one. A read-only file or folder is made writable for
    the moment it takes, then read-only again."""
    stream = path + MARK_STREAM
    try:
        os.remove(stream)
        return True
    except FileNotFoundError:
        return False
    except PermissionError:
        if not os.stat(path).st_file_attributes & stat.FILE_ATTRIBUTE_READONLY:
            raise
    except OSError as exc:
        if getattr(exc, "winerror", None) == ERROR_INVALID_NAME:
            return False                                # this drive keeps no streams, so no marks either
        raise
    os.chmod(path, stat.S_IWRITE)
    try:
        os.remove(stream)
    finally:
        os.chmod(path, stat.S_IREAD)
    return True


def strip_web_marks(folder: Path) -> int:
    """Remove every Zone.Identifier stream (the mark of a file from the web or from a downloaded .zip) from folder, the
    folders in it and their files. Returns how many were removed."""
    removed = int(_remove_mark(str(folder)))
    for root, dirs, names in os.walk(folder):
        for name in dirs + names:
            removed += _remove_mark(os.path.join(root, name))
    return removed


# ---------------------------------------------------------------------------
# refusals, the check and the swap
# ---------------------------------------------------------------------------

def _check_replaceable(folder: Path, target: Path) -> None:
    """Raise InstallError unless Set up may delete folder: the target, or <target>.new or <target>.old beside it.

    It may when folder is missing or empty, or is a copy of SAM Daybook (daybook\\__init__.py, or SETUP_MARK: a copy
    Set up was making or a folder it was deleting) with no notes and none of a developer's files in it. Anything
    else is kept: a link, a file, a copy that keeps its notes in its own data folder, a checkout, a folder of the
    user's own. Then the target is refused, with the reason of the folder beside it when that is the one. Nothing is
    written here.
    """
    if not os.path.lexists(folder):
        return
    is_target = _key(folder) == _key(target)

    def refuse(as_target: str, beside_target: str) -> None:
        reason = as_target if is_target else f"next to {folder}, {beside_target}"
        raise InstallError(BAD_TARGET.format(target=target, reason=reason))

    if os.path.islink(folder) or os.path.isjunction(folder):
        refuse("a link to another folder", "a link to another folder")
    if not folder.is_dir():
        refuse("a file, not a folder", "a file Set up did not make")
    if (folder / "data").is_dir():                      # a copy that keeps notes in its own folder (places.data_dirs)
        if is_target:
            raise InstallError(KEEPS_NOTES.format(target=target))
        refuse("", "a folder with notes in it")
    if any(os.path.lexists(folder / name) for name in DEVELOPER_ENTRIES):
        refuse("a folder with other files in it", "a folder Set up did not make")
    if (folder / "daybook" / "__init__.py").is_file() or (folder / SETUP_MARK).is_file():
        return
    if any(folder.iterdir()):
        refuse("a folder with other files in it", "a folder Set up did not make")


def _not_copied(source: Path) -> Callable[[str, List[str]], List[str]]:
    """shutil.copytree's ignore: the names in NOT_COPIED (any case) at the top of source, nothing deeper down."""
    top = _key(source)

    def ignore(folder: str, names: List[str]) -> List[str]:
        return [name for name in names if name.lower() in NOT_COPIED] if _key(folder) == top else []

    return ignore


def _refuse(source: Path, target: Path, new: Path, old: Path) -> None:
    """Raise InstallError when Set up must not install source into target. Nothing is written here; the target is
    judged by its text first, so a target on a missing server is refused without asking it."""
    problem = places.storage_problem(target)
    if problem:
        raise InstallError(BAD_TARGET.format(target=target, reason=problem))
    if _key(source) == _key(target):
        raise InstallError(BAD_TARGET.format(target=target, reason="the folder Set up copies from"))
    if any(_within(source, path) or _within(path, source) for path in (target, new, old)):
        raise InstallError(BAD_TARGET.format(target=target, reason=f"too close to {source}, the folder Set up "
                                                                    "copies from"))
    for folder in (target, new, old):                   # Set up deletes all three
        _check_replaceable(folder, target)
    lock_path = places.data_dirs(target)[0] / "instance.lock"
    if lock_path.is_file():                             # never created here: no lock file means it never ran
        lock = InstanceLock(lock_path)
        if not lock.acquire():
            raise InstallError(APP_OPEN)
        lock.release()


def check_copy(folder: Path) -> None:
    """Raise InstallError unless folder\\runtime\\python.exe imports daybook, fastapi and sqlite3."""
    python = folder / "runtime" / "python.exe"
    try:
        done = subprocess.run([str(python), "-c", CHECK_CODE], cwd=str(folder), capture_output=True, text=True,
                              errors="replace", timeout=CHECK_TIMEOUT_S,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise InstallError(FAILED.format(reason=f"the copy on this PC did not answer within {CHECK_TIMEOUT_S} s"))
    except OSError as exc:
        raise InstallError(FAILED.format(reason=f"the copy on this PC did not start ({_why(exc)})")) from exc
    if done.returncode != 0:
        lines = [line.strip() for line in (done.stderr or "").splitlines() if line.strip()]
        detail = lines[-1] if lines else f"exit code {done.returncode}"
        raise InstallError(FAILED.format(reason=f"the copy on this PC did not start ({detail})"))


def _swap(new: Path, target: Path, old: Path) -> None:
    """Put new in target's place: target to old, new to target, old removed. When new cannot go in, old goes back.

    An old folder left by an earlier Set up is that copy itself when target is missing (it could not be put back,
    MOVED_ASIDE), so it goes back first; beside a target it is only what could not be removed, so it goes. Either
    way only when it is still one Set up may delete (_check_replaceable): it may have appeared during the copy.
    """
    if os.path.lexists(old):
        _check_replaceable(old, target)
        try:
            if os.path.lexists(target):
                _remove(old)
            else:
                _rename(old, target)
        except OSError as exc:
            raise InstallError(FAILED.format(reason=f"Windows did not let Set up clear {old} ({_why(exc)})")) from exc
    had_one = os.path.lexists(target)
    if had_one:
        try:
            _rename(target, old)
        except OSError as exc:
            raise InstallError(FAILED.format(reason=f"Windows did not let Set up replace {target} ({_why(exc)})")) \
                from exc
    try:
        _rename(new, target)
    except OSError as exc:
        if had_one:
            try:
                _rename(old, target)
            except OSError as back:
                log.info("could not move %s back to %s: %s", old, target, back)
                raise InstallError(MOVED_ASIDE.format(target=target, old=old)) from exc
        raise InstallError(FAILED.format(reason=f"Windows did not let Set up replace {target} ({_why(exc)})")) from exc
    if had_one:
        _clear(old)


# ---------------------------------------------------------------------------
# shortcuts and the start
# ---------------------------------------------------------------------------

def desktop_shortcut_name(desktop: Path, pythonw: Path) -> str:
    """SAM Daybook.lnk, or SAM Daybook (installed).lnk when a SAM Daybook.lnk in that folder starts another copy (a
    developer's copy, for example), so that shortcut is kept. One that cannot be read counts as another copy's."""
    existing = Path(desktop) / SHORTCUT
    if not existing.is_file():
        return SHORTCUT
    try:
        points_at = shortcuts.read_shortcut(existing).get("TargetPath") or ""
    except Exception:
        log.info("could not read %s", existing, exc_info=True)
        return SHORTCUT_BESIDE_ANOTHER
    return SHORTCUT if points_at and _key(points_at) == _key(pythonw) else SHORTCUT_BESIDE_ANOTHER


def add_shortcuts(target: Path) -> Dict[str, Optional[str]]:
    """The desktop and Start menu icons (never Startup): target\\runtime\\pythonw.exe -m daybook in target, with the
    app's icon. Each is the .lnk path made, or None when Windows refused it."""
    pythonw = target / "runtime" / "pythonw.exe"
    icon = target / "web" / "icons" / "daybook.ico"
    made: Dict[str, Optional[str]] = {}
    for key, folder_of in (("desktop", places.desktop_folder), ("start_menu", places.programs_folder)):
        try:
            folder = folder_of()
            lnk = folder / desktop_shortcut_name(folder, pythonw)     # the same rule keeps a Start menu shortcut
            made[key] = str(shortcuts.create_shortcut(lnk, pythonw, LAUNCH_ARGS, target, icon, APP_NAME))
        except Exception:
            log.info("could not make the %s shortcut", key, exc_info=True)
            made[key] = None
    return made


def start_app(target: Path) -> None:
    """Start the installed copy as its desktop icon does: runtime\\pythonw.exe -m daybook in the app folder, detached,
    with no standard handles, so the launcher knows it has no console and shows any problem in a message box."""
    subprocess.Popen([str(target / "runtime" / "pythonw.exe"), "-m", "daybook"], cwd=str(target),
                     creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP, close_fds=True)


# ---------------------------------------------------------------------------
# install
# ---------------------------------------------------------------------------

def install(source: Path, target: Path, *, make_shortcuts: bool = True, start: bool = True,
            verify: bool = True) -> Dict[str, Any]:
    """Install the copy in source into target (see the module docstring). Raises InstallError with the sentence to
    show; returns {"target", "files", "bytes", "marks_removed", "shortcuts", "started"}."""
    source, target = Path(os.path.abspath(source)), Path(os.path.abspath(target))
    new, old = Path(f"{target}.new"), Path(f"{target}.old")
    _refuse(source, target, new, old)
    try:
        try:
            _remove(new)                                # left by a Set up that stopped part way (_check_replaceable)
        except OSError as exc:
            raise InstallError(FAILED.format(reason=f"Windows did not let Set up remove {new} ({_why(exc)})")) from exc
        try:
            new.mkdir(parents=True)
            (new / SETUP_MARK).write_text("Set up SAM Daybook is copying the app into this folder.\n",
                                          encoding="ascii")
            shutil.copytree(source, new, copy_function=shutil.copy2, ignore=_not_copied(source), dirs_exist_ok=True)
            (new / SETUP_MARK).unlink()                 # complete: daybook\__init__.py tells it is Set up's now
            marks = strip_web_marks(new)
            files, size = _count(new)
        except OSError as exc:
            raise InstallError(FAILED.format(reason=f"the copy to this PC failed ({_why(exc)})")) from exc
        if verify:
            check_copy(new)
        _swap(new, target, old)
    except BaseException:
        _clear(new)
        raise
    log.info("installed %s in %s: %d files, %d bytes, %d marks removed", source, target, files, size, marks)
    made = add_shortcuts(target) if make_shortcuts else {}
    started = False
    if start:
        try:
            start_app(target)
            started = True
        except OSError:
            log.info("could not start %s", target, exc_info=True)
    return {"target": str(target), "files": files, "bytes": size, "marks_removed": marks, "shortcuts": made,
            "started": started}


def finished(result: Dict[str, Any], shortcuts_wanted: bool) -> str:
    """The line Set up ends with. The .cmd then waits for a key without a prompt of its own."""
    if shortcuts_wanted and not result["shortcuts"].get("desktop"):
        return f"{NO_SHORTCUTS.format(target=result['target'])} {PRESS_ANY_KEY}"
    return (DONE if result["started"] else DONE_NOT_STARTED).format(target=result["target"])


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m daybook.install",
                                     description="Set up SAM Daybook on this PC. Set up SAM Daybook.cmd runs this.")
    parser.add_argument("--source", type=Path, required=True, help="the SAM Daybook folder to copy")
    parser.add_argument("--target", type=Path, default=None,
                        help=f"the folder to install into (default: {default_target()})")
    parser.add_argument("--no-shortcuts", action="store_true", help="make no desktop or Start menu icon")
    parser.add_argument("--no-start", action="store_true", help="do not start SAM Daybook when it is set up")
    args = parser.parse_args(argv)
    try:
        result = install(args.source, args.target or default_target(), make_shortcuts=not args.no_shortcuts,
                         start=not args.no_start)
    except InstallError as exc:
        print(exc)
        return 1
    except Exception as exc:                            # not foreseen: still one plain sentence
        log.info("Set up failed", exc_info=True)
        print(FAILED.format(reason=_why(exc)))
        return 1
    print(finished(result, not args.no_shortcuts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
