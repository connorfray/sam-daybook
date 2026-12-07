r"""Prove that a drive folder for sharing carries nothing of the builder's own: no notes, logs, paths, name or
developer files, no file that its MANIFEST.json does not list, and no file that differs from what it lists.

    PY scripts\bundle_check.py <folder>

<folder> is a drive (E:\) or a build folder with the drive's layout:

    Set up SAM Daybook.cmd, Start here.txt     the two files at the top
    SAM Daybook\                               the app: Start SAM Daybook.cmd, daybook\, web\, runtime\,
                                               VERSION.txt and MANIFEST.json

It reads every file there, and every named stream's name, and writes nothing. At the top of a drive it also reads the
two folders Windows keeps there: $RECYCLE.BIN may hold folders and desktop.ini files only (a file deleted from the
drive stays in it), and System Volume Information only IndexerVolumeGuid and WPSettings.dat, when Windows lets the
check list it (on NTFS only Windows may). In a build folder they are folders like any other. It prints one line per
problem, "<kind> <path>[: detail]", the path relative to <folder> with /, then "<n> files checked, <m> problems";
exit 0 when there is no problem, else 1.

    folder   a folder named like a developer's or like the app's own notes and logs (FORBIDDEN_DIRS). In
             SAM Daybook\runtime\Lib, where Python's standard library and the packages keep tests, docs and scripts
             of their own, only data, logs and .claude count. Also a folder that could not be listed
    file     a kind of file that holds notes or points at them (FORBIDDEN_FILES): a database with its journal, WAL
             and SHM files, a log, a shortcut, a workbook, a document, a mail, an archive, a backup, a vendor notes
             file, the files the app writes for Claude, the app's instance files and the pin's snapshot
    text     a file that holds one of FORBIDDEN_TEXT (the builder's private terms, below) as UTF-8, UTF-16-LE or
             UTF-16-BE text, in any capitals, binary files included; a file or folder whose name holds one; or a
             file that could not be read, so was not checked
    changed  a file whose size or SHA-256 is not what MANIFEST.json lists for it: changed after the build
    motw     a file or folder with the download mark (a Zone.Identifier stream): Windows would warn before it runs
    stream   any other named data stream on a file or folder, which robocopy and Python's copy2 carry along and
             Explorer does not show (on this PC a DLP agent tags files with one); or streams that could not be listed
    missing  a REQUIRED file, or a file that MANIFEST.json lists, is not there
    extra    anything at the top but the two files and the SAM Daybook folder (a folder named like one of the files
             counts), and on a drive Windows' two folders; a file under SAM Daybook that MANIFEST.json does not list;
             a folder under SAM Daybook with nothing in it; in Windows' two folders, anything Windows does not keep
             there; a link anywhere (robocopy copies what a link points at)
    eol      Set up SAM Daybook.cmd, Start here.txt or SAM Daybook\Start SAM Daybook.cmd without CRLF line ends,
             which cmd.exe and Notepad need

FORBIDDEN_TEXT is read from private_terms.txt in the app folder, when there is one: one term on each line (your
Windows user name, your name, your surname alone, the names of synced folders), blank lines and lines that start
with # left out. Git ignores the file, so the terms never travel themselves. Without the file no text is looked for.

MANIFEST.json, which build_usb writes, is the list of what may travel:

    {"files": [{"path": "daybook/app.py", "bytes": 1234, "sha256": "<64 hex digits>"}, ...],
     "top": [{"path": "Set up SAM Daybook.cmd", "bytes": ..., "sha256": ...}, {"path": "Start here.txt", ...}]}

"files" has one entry for every file under SAM Daybook but the manifest itself, each path relative to SAM Daybook
with /, and "top" one for each of the two files at the top (other keys are allowed). Paths are compared in any
capitals, as Windows compares them. A manifest without both lists, or with an entry that has no size or SHA-256, is
one problem line, not one line for each file.
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import re
from ctypes import wintypes
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

APP = "SAM Daybook"
MANIFEST = "SAM Daybook/MANIFEST.json"
REQUIRED = ("Set up SAM Daybook.cmd", "Start here.txt", "SAM Daybook/Start SAM Daybook.cmd",
            "SAM Daybook/daybook/__main__.py", "SAM Daybook/web/index.html", "SAM Daybook/runtime/pythonw.exe",
            "SAM Daybook/runtime/python312._pth", "SAM Daybook/MANIFEST.json")
# What may sit at the top of the drive: the two files, the SAM Daybook folder, and the two folders Windows keeps on
# a drive, holding only what Windows keeps in them on a removable drive: desktop.ini in each folder of $RECYCLE.BIN,
# at any depth, and the search index's and storage settings' files at the top of System Volume Information
TOP_FILES = ("Set up SAM Daybook.cmd", "Start here.txt")
TOP = TOP_FILES + (APP,)
RECYCLE_BIN = "$RECYCLE.BIN"
SYSTEM_VOLUME_INFORMATION = "System Volume Information"
WINDOWS_FOLDERS = (SYSTEM_VOLUME_INFORMATION, RECYCLE_BIN)
WINDOWS_FILES = {RECYCLE_BIN: ("desktop.ini",), SYSTEM_VOLUME_INFORMATION: ("IndexerVolumeGuid", "WPSettings.dat")}
CRLF_FILES = ("Set up SAM Daybook.cmd", "Start here.txt", "SAM Daybook/Start SAM Daybook.cmd")

FORBIDDEN_DIRS = {"data", "logs", "_acceptance", ".venv", ".claude", ".git", "tests", "scripts", "docs", "shots"}
RUNTIME_LIB = ("sam daybook", "runtime", "lib")                         # in lower case
FORBIDDEN_IN_RUNTIME_LIB = {"data", "logs", ".claude"}
FORBIDDEN_FILES = re.compile(r".*(\.db|\.db-journal|\.db-wal|\.db-shm|\.sqlite|\.sqlite3|\.log|\.log\.\d+|\.lnk"
                             r"|\.xlsx|\.xlsm|\.xls|\.csv|\.docx?|\.pptx?|\.pdf|\.msg|\.eml|\.bak|\.zip|_Notes\.md)"
                             r"|instance\.json|instance\.lock|CLAUDE\.md|Coming_Up\.md|usb_pin_snapshot\.json"
                             r"|pre_pin_.*", re.IGNORECASE | re.DOTALL)
PRIVATE_TERMS_FILE = "private_terms.txt"


def private_terms(app_dir: Path) -> Tuple[str, ...]:
    """The terms of <app_dir>/private_terms.txt, in the file's order: one on each line, blank lines and lines that
    start with # left out. () when there is no such file."""
    try:
        lines = (Path(app_dir) / PRIVATE_TERMS_FILE).read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return ()
    return tuple(line.strip() for line in lines if line.strip() and not line.strip().startswith("#"))


# Text that must not travel: the builder's own (a user name, folder names, a name; a surname alone also finds the
# name written "Surname, First" and in a mail address)
FORBIDDEN_TEXT = private_terms(Path(__file__).resolve().parent.parent)
ENCODINGS = ("UTF-8", "UTF-16-LE", "UTF-16-BE")
MARK = "Zone.Identifier"
MARK_STREAM = ":" + MARK
CHUNK = 1 << 20                                                         # bytes read at a time
SHA256 = re.compile(r"[0-9a-f]{64}")

# Windows' stream list (FindFirstStreamW), and whether a drive keeps named streams at all (FAT and exFAT do not)
ERROR_HANDLE_EOF = 38
FILE_NAMED_STREAMS = 0x00040000
_INVALID_HANDLE = wintypes.HANDLE(-1).value


class _FindStreamData(ctypes.Structure):
    _fields_ = [("StreamSize", ctypes.c_longlong), ("cStreamName", ctypes.c_wchar * 296)]


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_FindFirstStreamW = _kernel32.FindFirstStreamW
_FindFirstStreamW.restype = wintypes.HANDLE
_FindFirstStreamW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
_FindNextStreamW = _kernel32.FindNextStreamW
_FindNextStreamW.restype = wintypes.BOOL
_FindNextStreamW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
_FindClose = _kernel32.FindClose
_FindClose.restype = wintypes.BOOL
_FindClose.argtypes = [wintypes.HANDLE]
_GetVolumePathNameW = _kernel32.GetVolumePathNameW
_GetVolumePathNameW.restype = wintypes.BOOL
_GetVolumePathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
_GetVolumeInformationW = _kernel32.GetVolumeInformationW
_GetVolumeInformationW.restype = wintypes.BOOL
_GetVolumeInformationW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD, wintypes.LPDWORD,
                                   wintypes.LPDWORD, wintypes.LPDWORD, wintypes.LPWSTR, wintypes.DWORD]

Entry = Tuple[str, int, str]                                            # a manifest entry: path, bytes, sha256


def _why(exc: BaseException) -> str:
    """The short reason a read failed, for a problem line."""
    if isinstance(exc, OSError) and exc.strerror:
        return exc.strerror
    return str(exc) or type(exc).__name__


def read_file(path) -> Tuple[List[str], int, str]:
    """What the file holds that must not travel, and what it is, from one read: each FORBIDDEN_TEXT it holds, with the
    encodings it was found in, like "dwhit07 (UTF-16-LE)", in the order of FORBIDDEN_TEXT; its size in bytes; and its
    SHA-256 in hex. The file is read CHUNK bytes at a time and compared in lower case (ASCII letters), so a text split
    across two reads, or written in other capitals, is still found. Raises OSError when it cannot be read."""
    needles = [(text, encoding, text.encode(encoding).lower()) for text in FORBIDDEN_TEXT for encoding in ENCODINGS]
    keep = max((len(needle) for _, _, needle in needles), default=1) - 1           # the end of one read, kept for the next
    found: Set[Tuple[str, str]] = set()
    digest = hashlib.sha256()
    size = 0
    tail = b""
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(CHUNK)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
            window = tail + chunk.lower()
            for text, encoding, needle in needles:
                if needle in window:
                    found.add((text, encoding))
            tail = window[-keep:]
    hits = []
    for text in FORBIDDEN_TEXT:
        encodings = [encoding for encoding in ENCODINGS if (text, encoding) in found]
        if encodings:
            hits.append(f"{text} ({' and '.join(encodings)})")
    return hits, size, digest.hexdigest()


def found_text(path) -> List[str]:
    """Each FORBIDDEN_TEXT the file holds (see read_file). Raises OSError when it cannot be read."""
    return read_file(path)[0]


def text_in_name(name: str) -> List[str]:
    """Each FORBIDDEN_TEXT that the file or folder name holds, in any capitals."""
    lower = name.lower()
    return [text for text in FORBIDDEN_TEXT if text.lower() in lower]


def has_mark(path) -> bool:
    """The file has the download mark. A drive that keeps no streams (FAT, exFAT) has none."""
    try:
        with open(f"{path}{MARK_STREAM}", "rb"):
            return True
    except OSError:
        return False


def streams_kept(root) -> bool:
    """The drive that holds root keeps named streams (NTFS and ReFS do; FAT and exFAT do not, so a file there has
    none). True when Windows cannot tell, so that every file is then asked."""
    path = os.path.abspath(os.fspath(root))
    volume = ctypes.create_unicode_buffer(1024)
    flags = wintypes.DWORD()
    if not _GetVolumePathNameW(path, volume, len(volume)):
        return True
    if not _GetVolumeInformationW(volume.value, None, 0, None, None, ctypes.byref(flags), None, 0):
        return True
    return bool(flags.value & FILE_NAMED_STREAMS)


def named_streams(path) -> List[str]:
    """The names of the named data streams on the file or folder at path, like ["Zone.Identifier"], in the order
    Windows lists them; [] when it has none. Raises OSError when Windows cannot list them."""
    data = _FindStreamData()
    handle = _FindFirstStreamW(os.fspath(path), 0, ctypes.byref(data), 0)
    if handle is None or handle == _INVALID_HANDLE:
        error = ctypes.get_last_error()
        if error == ERROR_HANDLE_EOF:                                   # a folder with none
            return []
        raise ctypes.WinError(error)
    names: List[str] = []
    try:
        while True:
            name = data.cStreamName[1:].rsplit(":", 1)[0]           # ":name:$DATA"; "::$DATA" is the file itself
            if name:
                names.append(name)
            if not _FindNextStreamW(handle, ctypes.byref(data)):
                error = ctypes.get_last_error()
                if error != ERROR_HANDLE_EOF:
                    raise ctypes.WinError(error)
                return names
    finally:
        _FindClose(handle)


def crlf_only(data: bytes) -> bool:
    """Every line end is CRLF, and there is at least one."""
    crlf = data.count(b"\r\n")
    return crlf > 0 and data.count(b"\n") == crlf and data.count(b"\r") == crlf


def forbidden_folder(parts: Sequence[str]) -> bool:
    """The folder at parts (its names from the top down) is named like a developer's or like the app's notes and
    logs. Inside SAM Daybook\\runtime\\Lib only data, logs and .claude count."""
    lower = tuple(part.lower() for part in parts)
    if len(lower) > len(RUNTIME_LIB) and lower[:len(RUNTIME_LIB)] == RUNTIME_LIB:
        return lower[-1] in FORBIDDEN_IN_RUNTIME_LIB
    return lower[-1] in FORBIDDEN_DIRS


def drive_root(path) -> bool:
    """path is the top of a drive (E:\\) or of a network share, from its text alone."""
    return os.path.splitdrive(os.path.abspath(os.fspath(path)))[1] in ("\\", "/")


def _entries(entries, key: str) -> Dict[str, Entry]:
    """The entries of one list in MANIFEST.json by path in lower case. Raises ValueError for a list that is not
    one, or an entry without a path, a size and a SHA-256, or a path listed twice."""
    if not isinstance(entries, list):
        raise ValueError(f'no "{key}" list')
    found: Dict[str, Entry] = {}
    for entry in entries:
        if not (isinstance(entry, dict) and isinstance(entry.get("path"), str) and entry["path"]
                and type(entry.get("bytes")) is int and entry["bytes"] >= 0
                and isinstance(entry.get("sha256"), str) and SHA256.fullmatch(entry["sha256"])):
            raise ValueError(f'an entry in "{key}" without a path, bytes and sha256: {json.dumps(entry)[:80]}')
        lower = entry["path"].lower()
        if lower in found:
            raise ValueError(f'"{key}" lists {entry["path"]} twice')
        found[lower] = (entry["path"], entry["bytes"], entry["sha256"])
    return found


def manifest_entries(root: Path) -> Tuple[Dict[str, Entry], Dict[str, Entry]]:
    """What root's MANIFEST.json lists, by path in lower case, as (path, bytes, sha256): the files under SAM Daybook,
    relative to it with /, then the two files at the top. Raises OSError when it cannot be read, and ValueError when
    it does not hold both lists, an entry has no size or SHA-256, or the top list is not the two TOP_FILES."""
    data = json.loads((Path(root) / MANIFEST).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError('not an object with "files" and "top" lists')
    files, top = _entries(data.get("files"), "files"), _entries(data.get("top"), "top")
    if sorted(top) != sorted(name.lower() for name in TOP_FILES):
        raise ValueError(f'"top" does not list {" and ".join(TOP_FILES)}, and nothing else')
    return files, top


def manifest_paths(root: Path) -> Set[str]:
    """The paths that root's MANIFEST.json lists under SAM Daybook, relative to it with /. Raises as
    manifest_entries does."""
    return {path for path, _, _ in manifest_entries(root)[0].values()}


class _Scan:
    """One pass over a drive folder; see scan()."""

    def __init__(self, root: Path, at_drive: bool) -> None:
        self.root = root
        self.at_drive = at_drive
        self.problems: List[str] = []
        self.files = 0
        self.listed: Optional[Dict[str, Entry]] = None      # None: no list to compare with
        self.top_listed: Optional[Dict[str, Entry]] = None
        self.seen: Set[str] = set()                          # files under SAM Daybook, relative to it, in lower case
        self.with_streams = streams_kept(root)

    @staticmethod
    def _listing(folder: str) -> List[os.DirEntry]:
        with os.scandir(folder) as found:
            return sorted(found, key=lambda entry: (entry.name.lower(), entry.name))

    def streams(self, path: str, rel: str) -> None:
        if not self.with_streams:
            return
        try:
            names = named_streams(path)
        except OSError as exc:
            self.problems.append(f"stream {rel}: could not list its streams ({_why(exc)})")
            return
        for name in names:
            self.problems.append(f"motw {rel}" if name.lower() == MARK.lower() else f"stream {rel}:{name}")

    def file(self, path: str, rel: str, expected: Optional[Entry]) -> None:
        """The checks of one file: its kind, its name, its text, whether it is the file the manifest lists, its
        streams and its line ends."""
        self.files += 1
        name = os.path.basename(path)
        if FORBIDDEN_FILES.fullmatch(name):
            self.problems.append(f"file {rel}")
        self.problems.extend(f"text {rel}: {text} (in its name)" for text in text_in_name(name))
        try:
            hits, size, digest = read_file(path)
        except OSError as exc:
            self.problems.append(f"text {rel}: could not read it ({_why(exc)})")
        else:
            self.problems.extend(f"text {rel}: {hit}" for hit in hits)
            if expected is not None and (size, digest) != expected[1:]:
                self.problems.append(f"changed {rel}: not the file MANIFEST.json lists")
        self.streams(path, rel)
        if rel.lower() in {crlf.lower() for crlf in CRLF_FILES}:
            try:
                data = Path(path).read_bytes()
            except OSError:
                return                                       # reported above: could not read it
            if not crlf_only(data):
                self.problems.append(f"eol {rel}: line ends are not CRLF")

    def folder(self, path: str, parts: Tuple[str, ...]) -> None:
        """Everything in the folder at path, whose names from the top down are parts."""
        try:
            entries = self._listing(path)
        except OSError as exc:
            self.problems.append(f"folder {'/'.join(parts) or '.'}: could not list it ({_why(exc)})")
            return
        if not entries and len(parts) > 1 and parts[0].lower() == APP.lower():
            self.problems.append(f"extra {'/'.join(parts)}: a folder with nothing in it")
        for entry in entries:
            here = parts + (entry.name,)
            rel = "/".join(here)
            name = entry.name.lower()
            link = entry.is_symlink() or entry.is_junction()
            is_dir = not link and entry.is_dir(follow_symlinks=False)
            if not parts and self.at_drive and is_dir and name in {f.lower() for f in WINDOWS_FOLDERS}:
                self.windows_folder(entry.path, entry.name)
                continue
            if link:
                self.problems.append(f"extra {rel}: a link")
                continue
            if not parts and name not in ({APP.lower()} if is_dir else {f.lower() for f in TOP_FILES}):
                self.problems.append(f"extra {rel}")         # a folder named like one of the two files counts too
            if is_dir:
                if forbidden_folder(here):
                    self.problems.append(f"folder {rel}")
                self.problems.extend(f"text {rel}: {text} (in its name)" for text in text_in_name(entry.name))
                self.streams(entry.path, rel)
                self.folder(entry.path, here)
                continue
            expected = None
            if parts and parts[0].lower() == APP.lower():
                key = "/".join(here[1:]).lower()
                self.seen.add(key)
                if self.listed is not None and rel.lower() != MANIFEST.lower():
                    expected = self.listed.get(key)
                    if expected is None:
                        self.problems.append(f"extra {rel}")
            elif not parts and self.top_listed is not None:
                expected = self.top_listed.get(name)       # one of the two files (any other was reported above)
            self.file(entry.path, rel, expected)

    def windows_folder(self, path: str, name: str) -> None:
        """$RECYCLE.BIN or System Volume Information at the top of a drive: anything in it that Windows does not
        keep there is extra (a link too), and what is there is read like any other file. $RECYCLE.BIN is read at
        every depth; System Volume Information only when Windows lets the check list it (on NTFS only Windows
        may), and a folder in it is extra."""
        recycle = name.lower() == RECYCLE_BIN.lower()
        kept = {file.lower() for file in WINDOWS_FILES[RECYCLE_BIN if recycle else SYSTEM_VOLUME_INFORMATION]}

        def inside(folder: str, parts: Tuple[str, ...]) -> None:
            try:
                entries = self._listing(folder)
            except PermissionError as exc:
                if not recycle and len(parts) == 1:
                    return                                   # NTFS: Windows' own, which no one else may list
                self.problems.append(f"folder {'/'.join(parts)}: could not list it ({_why(exc)})")
                return
            except OSError as exc:
                self.problems.append(f"folder {'/'.join(parts)}: could not list it ({_why(exc)})")
                return
            for entry in entries:
                here = parts + (entry.name,)
                rel = "/".join(here)
                if entry.is_symlink() or entry.is_junction():
                    self.problems.append(f"extra {rel}: a link")
                elif entry.is_dir(follow_symlinks=False):
                    if recycle:
                        inside(entry.path, here)
                    else:
                        self.problems.append(f"extra {rel}")
                else:
                    if entry.name.lower() not in kept:
                        self.problems.append(f"extra {rel}")
                    self.file(entry.path, rel, None)

        inside(path, (name,))


def windows_folder_problems(path) -> List[str]:
    """The problem lines scan reports at the top of a drive for $RECYCLE.BIN or System Volume Information at path
    (a folder at the top of a drive); [] when it holds only what Windows keeps there."""
    path = Path(path)
    found = _Scan(path.parent, at_drive=True)
    found.windows_folder(str(path), path.name)
    return found.problems


def scan(root: Path, *, drive: Optional[bool] = None) -> Tuple[List[str], int]:
    """The problem lines for the drive folder root (see the module docstring), and the number of files checked.
    drive tells whether root is the top of a drive, where Windows keeps its two folders; by default, from root's
    path (drive_root).

    Folders are read with their names sorted, a folder's own lines before what is in it; links are reported and not
    followed. The missing files come last."""
    root = Path(root)
    found = _Scan(root, drive_root(root) if drive is None else drive)
    no_list = None
    if (root / MANIFEST).is_file():
        try:
            found.listed, found.top_listed = manifest_entries(root)
        except (OSError, ValueError) as exc:
            no_list = f"missing {MANIFEST}: no list of files in it ({_why(exc)})"
    if root.is_dir():
        found.folder(str(root), ())
    problems = found.problems
    for rel in REQUIRED:
        if not (root / rel).is_file():
            problems.append(f"missing {rel}")
    if found.listed is not None:
        required = {rel.lower() for rel in REQUIRED}
        for key, (path, _, _) in sorted(found.listed.items()):
            if key not in found.seen and f"{APP}/{key}".lower() not in required:
                problems.append(f"missing {APP}/{path}: listed in MANIFEST.json")
    if no_list is not None:
        problems.append(no_list)
    return problems, found.files


def check(root: Path, *, drive: Optional[bool] = None) -> List[str]:
    """One line per problem in the drive folder root, "<kind> <relative path>[: detail]"; [] when it is clean."""
    return scan(root, drive=drive)[0]


def summary(files: int, problems: int) -> str:
    """The last line: "<n> files checked, <m> problems", with the singular for 1."""
    return (f"{files:,} {'file' if files == 1 else 'files'} checked, "
            f"{problems:,} {'problem' if problems == 1 else 'problems'}")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Check that a SAM Daybook drive folder carries nothing private "
                                                 "and nothing that its MANIFEST.json does not list.")
    parser.add_argument("folder", type=Path, help="a drive, like E:\\, or a build folder with the drive's layout")
    args = parser.parse_args(argv)
    problems, files = scan(args.folder)
    for line in problems:
        print(line)
    print(summary(files, len(problems)))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
