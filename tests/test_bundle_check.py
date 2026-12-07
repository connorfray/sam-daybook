"""scripts/bundle_check.py: the proof that a drive folder carries nothing of the builder's own.

Each test builds a small drive folder in its own temp folder with make_minimal_bundle (the REQUIRED files, CRLF line
ends where the check reads them, and a MANIFEST.json that lists every file under SAM Daybook and the two at the top
with their sizes and SHA-256, as build_usb writes it), then plants what a careless build or a reused drive could
carry: notes, logs, a developer's folders, a path or the name in a file or a name, a download mark or another named
stream, a shortcut, LF line ends, a link, a file changed after the build, a file deleted into the recycle bin. A
temp folder stands for a drive with drive=True. Nothing is written outside pytest's temp folders.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
from typing import Callable, Union

import pytest

ROOT = Path(__file__).resolve().parent.parent
MARK = "[ZoneTransfer]\r\nZoneId=3\r\n"              # the download mark Windows adds to a file from the web

# What make_minimal_bundle writes besides the manifest. The three files cmd.exe and Notepad read have CRLF line
# ends; the stand-ins never run.
MINIMAL = {
    "Set up SAM Daybook.cmd": b"@echo off\r\necho Setting up SAM Daybook on this PC.\r\npause\r\n",
    "Start here.txt": b"SAM Daybook: start here\r\n\r\nDouble-click Set up SAM Daybook on this drive.\r\n",
    "SAM Daybook/Start SAM Daybook.cmd": b'@echo off\r\nstart "" /D "%~dp0" "%~dp0runtime\\pythonw.exe" -m daybook\r\n',
    "SAM Daybook/daybook/__main__.py": b'"""SAM Daybook."""\n',
    "SAM Daybook/web/index.html": b"<!doctype html>\n<title>SAM Daybook</title>\n",
    "SAM Daybook/runtime/pythonw.exe": b"MZ a stand-in, never run",
    "SAM Daybook/runtime/python312._pth": b"Lib\r\nDLLs\r\n..\r\nLib\\site-packages\r\n",
}


def load_bundle_check():
    spec = importlib.util.spec_from_file_location("bundle_check", ROOT / "scripts" / "bundle_check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bundle_check = load_bundle_check()

# A builder's private terms, as private_terms.txt would list them (all made up): a Windows user name, a synced folder,
# a name, the surname alone (it also finds "Whitlock, Dana" and a mail address), a library and a file
PRIVATE_TERMS = ("dwhit07", "OneDrive - Larkfield Group", "Dana Whitlock", "Whitlock", "Larkfield-Current Renewals",
                 "People_File.md")


@pytest.fixture(autouse=True)
def private_terms(monkeypatch):
    monkeypatch.setattr(bundle_check, "FORBIDDEN_TEXT", PRIVATE_TERMS)


def test_without_private_terms_no_text_is_looked_for(tmp_path, monkeypatch):
    monkeypatch.setattr(bundle_check, "FORBIDDEN_TEXT", ())
    make_minimal_bundle(tmp_path)
    at(tmp_path, "SAM Daybook/web/y.bin").write_bytes(b"dwhit07 Dana Whitlock")
    list_in_manifest(tmp_path)
    assert bundle_check.check(tmp_path) == []


def test_private_terms_come_from_the_untracked_file(tmp_path):
    assert bundle_check.private_terms(tmp_path) == ()
    (tmp_path / bundle_check.PRIVATE_TERMS_FILE).write_text("# mine\ndwhit07\n\n  Dana Whitlock \n", encoding="utf-8")
    assert bundle_check.private_terms(tmp_path) == ("dwhit07", "Dana Whitlock")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

Item = Union[str, Callable[[Path], None]]


def at(root: Path, rel: str) -> Path:
    """root/rel, with the folders above it made."""
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def utf16_text(rel: str, text: str) -> Callable[[Path], None]:
    """A binary file holding text as UTF-16-LE, the way Windows keeps a path in a shortcut or a program's
    resources."""
    def write(root: Path) -> None:
        at(root, rel).write_bytes(b"\x00\x01\x02" + text.encode("utf-16-le") + b"\x00\x00\x03")
    return write


def motw(rel: str) -> Callable[[Path], None]:
    """The download mark (a Zone.Identifier stream) on the file, made empty first when it is not there."""
    def write(root: Path) -> None:
        path = at(root, rel)
        if not path.exists():
            path.write_bytes(b"")
        with open(str(path) + ":Zone.Identifier", "w", encoding="ascii") as fh:
            fh.write(MARK)
    return write


def lf_only(rel: str) -> Callable[[Path], None]:
    """The file with LF line ends, as a checkout or an archive without .gitattributes could give it."""
    def write(root: Path) -> None:
        path = at(root, rel)
        data = path.read_bytes() if path.exists() else b"line one\r\nline two\r\n"
        path.write_bytes(data.replace(b"\r\n", b"\n"))
    return write


def stream(rel: str, name: str, data: bytes = b"x") -> Callable[[Path], None]:
    """A named data stream on the file or folder at rel (an empty file is made first when nothing is there), as a
    DLP agent leaves one, or a copy that carries streams along (robocopy, Python's copy2)."""
    def write(root: Path) -> None:
        path = at(root, rel)
        if not path.exists():
            path.write_bytes(b"")
        with open(f"{path}:{name}", "wb") as fh:
            fh.write(data)
    return write


def plant(root: Path, *items: Item) -> None:
    """Write each item under root: a relative path is an empty file; utf16_text, motw, lf_only and stream make the
    others."""
    for item in items:
        if isinstance(item, str):
            at(root, item).write_bytes(b"")
        else:
            item(root)


def list_in_manifest(root: Path) -> None:
    """Write SAM Daybook\\MANIFEST.json as build_usb does: every file under SAM Daybook but the manifest itself, by
    its path relative to that folder with /, with its size and SHA-256; then the two files at the top the same way."""
    app = root / "SAM Daybook"

    def entry(path: Path, rel: str) -> dict:
        data = path.read_bytes()
        return {"path": rel, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}

    files = [entry(p, p.relative_to(app).as_posix()) for p in sorted(app.rglob("*"))
             if p.is_file() and p != app / "MANIFEST.json"]
    top = [entry(root / name, name) for name in bundle_check.TOP_FILES if (root / name).is_file()]
    (app / "MANIFEST.json").write_text(json.dumps({"files": files, "top": top}, indent=1), encoding="utf-8")


def make_minimal_bundle(root: Path) -> Path:
    """The REQUIRED files, with CRLF line ends where the check reads them, and a MANIFEST.json that lists them."""
    for rel, data in MINIMAL.items():
        at(root, rel).write_bytes(data)
    list_in_manifest(root)
    return root


# ---------------------------------------------------------------------------
# the plan's tests
# ---------------------------------------------------------------------------

def test_a_clean_bundle_passes(tmp_path):
    make_minimal_bundle(tmp_path)
    assert bundle_check.check(tmp_path) == []
    assert set(MINIMAL) | {"SAM Daybook/MANIFEST.json"} == set(bundle_check.REQUIRED)


def test_each_kind_of_problem_is_reported(tmp_path):
    make_minimal_bundle(tmp_path)
    plant(tmp_path, "SAM Daybook/data/daybook.db", "SAM Daybook/logs/app.log", "SAM Daybook/.claude/skills/x/SKILL.md",
          utf16_text("SAM Daybook/daybook/x.pyc", "dwhit07"), motw("SAM Daybook/web/index.html"), "shortcut.lnk",
          "Renewal notes.docx", lf_only("Set up SAM Daybook.cmd"))
    (tmp_path / "Start here.txt").unlink()
    kinds = sorted({line.split()[0] for line in bundle_check.check(tmp_path)})
    # the plan's seven kinds, and changed: the .cmd made LF-only is not the file MANIFEST.json lists
    assert kinds == ["changed", "eol", "extra", "file", "folder", "missing", "motw", "text"]
    # one line per problem, in the order the folders are read (names sorted), the missing files last
    assert bundle_check.check(tmp_path) == [
        "extra Renewal notes.docx",
        "file Renewal notes.docx",
        "folder SAM Daybook/.claude",
        "extra SAM Daybook/.claude/skills/x/SKILL.md",
        "folder SAM Daybook/data",
        "extra SAM Daybook/data/daybook.db",
        "file SAM Daybook/data/daybook.db",
        "extra SAM Daybook/daybook/x.pyc",
        "text SAM Daybook/daybook/x.pyc: dwhit07 (UTF-16-LE)",
        "folder SAM Daybook/logs",
        "extra SAM Daybook/logs/app.log",
        "file SAM Daybook/logs/app.log",
        "motw SAM Daybook/web/index.html",
        "changed Set up SAM Daybook.cmd: not the file MANIFEST.json lists",
        "eol Set up SAM Daybook.cmd: line ends are not CRLF",
        "extra shortcut.lnk",
        "file shortcut.lnk",
        "missing Start here.txt",
    ]


def test_a_file_the_manifest_does_not_list_is_extra(tmp_path):       # make_minimal_bundle writes a matching manifest
    make_minimal_bundle(tmp_path); plant(tmp_path, "SAM Daybook/web/notes.txt")
    assert bundle_check.check(tmp_path) == ["extra SAM Daybook/web/notes.txt"]


def test_stdlib_test_folders_in_the_runtime_are_allowed(tmp_path):     # runtime\Lib\email\tests -> no problem
    make_minimal_bundle(tmp_path)
    lib = "SAM Daybook/runtime/Lib"
    plant(tmp_path, f"{lib}/email/tests/test_email.py", f"{lib}/site-packages/pkg/docs/index.txt",
          f"{lib}/site-packages/pkg/scripts/run.py", f"{lib}/site-packages/pkg/tests/test_pkg.py")
    list_in_manifest(tmp_path)
    assert bundle_check.check(tmp_path) == []
    # in the runtime's Lib, data, logs and .claude still count; anywhere else, every developer folder does
    plant(tmp_path, f"{lib}/site-packages/pkg/data/x.json", f"{lib}/logs/x.txt", f"{lib}/.claude/x.md",
          "SAM Daybook/runtime/tests/test_x.py", "SAM Daybook/web/docs/x.md")
    list_in_manifest(tmp_path)
    assert bundle_check.check(tmp_path) == [
        "folder SAM Daybook/runtime/Lib/.claude",
        "folder SAM Daybook/runtime/Lib/logs",
        "folder SAM Daybook/runtime/Lib/site-packages/pkg/data",
        "folder SAM Daybook/runtime/tests",
        "folder SAM Daybook/web/docs",
    ]


# ---------------------------------------------------------------------------
# each rule in detail
# ---------------------------------------------------------------------------

def test_text_is_found_as_utf8_or_utf16_in_any_case(tmp_path, monkeypatch):
    make_minimal_bundle(tmp_path)
    at(tmp_path, "SAM Daybook/runtime/DLLs/x.pyd").write_bytes(
        b"MZ\x00\x01" + "C:\\USERS\\DWHIT07\\onedrive - larkfield group\\Desktop".encode("utf-8") + b"\x00")
    at(tmp_path, "SAM Daybook/web/icons/x.ico").write_bytes(
        "Dana Whitlock".encode("utf-16-le") + b"\x00\xff" + "People_File.md".encode("utf-8")
        + "people_file.md".encode("utf-16-le"))
    # the surname alone, as a directory writes a name ("Whitlock, Dana") or in a mail address, and UTF-16-BE
    at(tmp_path, "SAM Daybook/web/y.bin").write_bytes(
        "DWHIT07".encode("utf-16-be") + b"|Whitlock, Dana <dana.whitlock@larkfield.example>")
    list_in_manifest(tmp_path)
    expected = [
        "text SAM Daybook/runtime/DLLs/x.pyd: dwhit07 (UTF-8)",
        "text SAM Daybook/runtime/DLLs/x.pyd: OneDrive - Larkfield Group (UTF-8)",
        "text SAM Daybook/web/icons/x.ico: Dana Whitlock (UTF-16-LE)",
        # the bytes are read as they come, so UTF-16 text after another letter also reads as the other byte order
        "text SAM Daybook/web/icons/x.ico: Whitlock (UTF-16-LE and UTF-16-BE)",
        "text SAM Daybook/web/icons/x.ico: People_File.md (UTF-8 and UTF-16-LE)",
        "text SAM Daybook/web/y.bin: dwhit07 (UTF-16-BE)",
        "text SAM Daybook/web/y.bin: Whitlock (UTF-8)",
    ]
    assert bundle_check.check(tmp_path) == expected
    monkeypatch.setattr(bundle_check, "CHUNK", 7)          # every text is split across reads: still found
    assert bundle_check.check(tmp_path) == expected


@pytest.mark.parametrize("data", [b"@echo off\nexit /b 0\n", b"@echo off\r\nexit /b 0\n", b"@echo off\rexit /b 0\r",
                                  b"@echo off"], ids=["lf", "mixed", "cr", "none"])
def test_the_files_windows_reads_need_crlf_line_ends(tmp_path, data):
    make_minimal_bundle(tmp_path)
    (tmp_path / "SAM Daybook" / "Start SAM Daybook.cmd").write_bytes(data)
    list_in_manifest(tmp_path)
    assert bundle_check.check(tmp_path) == ["eol SAM Daybook/Start SAM Daybook.cmd: line ends are not CRLF"]


def test_only_the_bundle_and_the_folders_windows_keeps_sit_at_the_top(tmp_path):
    make_minimal_bundle(tmp_path)
    plant(tmp_path, "System Volume Information/IndexerVolumeGuid", "$RECYCLE.BIN/S-1-5-21-1/desktop.ini")
    assert bundle_check.check(tmp_path, drive=True) == []    # Windows' own folders on a drive, as it keeps them
    plant(tmp_path, "autorun.inf", "SAM Daybook old/daybook/__main__.py", "Vendors/Voxmere/Voxmere_Notes.md")
    assert bundle_check.check(tmp_path, drive=True) == [
        "extra autorun.inf",
        "extra SAM Daybook old",
        "extra Vendors",
        "file Vendors/Voxmere/Voxmere_Notes.md",
    ]


def test_windows_folders_hold_only_what_windows_keeps_there(tmp_path):
    """At the top of a drive, $RECYCLE.BIN may hold folders and desktop.ini files only (a file deleted from the drive
    stays there and travels with it), and System Volume Information only the search index's IndexerVolumeGuid and
    WPSettings.dat, when Windows lets the check list it (on NTFS only Windows may). What is there is read like any
    other file."""
    import _winapi
    drive = make_minimal_bundle(tmp_path / "drive")
    plant(drive, "System Volume Information/IndexerVolumeGuid", "System Volume Information/WPSettings.dat",
          "$RECYCLE.BIN/S-1-5-21-1/desktop.ini", "$RECYCLE.BIN/S-1-5-21-2/desktop.ini")
    assert bundle_check.check(drive, drive=True) == []
    plant(drive, "$RECYCLE.BIN/S-1-5-21-1/$RQ3A1B2.xlsx", "System Volume Information/notes.txt",
          "System Volume Information/tracking/x.dat")
    (drive / "$RECYCLE.BIN" / "S-1-5-21-2" / "desktop.ini").write_text("C:\\Users\\dwhit07", encoding="utf-8")
    elsewhere = tmp_path / "Elsewhere"
    plant(elsewhere, "Q3 notes.txt")
    link = drive / "$RECYCLE.BIN" / "S-1-5-21-3"
    _winapi.CreateJunction(str(elsewhere), str(link))
    try:
        assert bundle_check.check(drive, drive=True) == [
            "extra $RECYCLE.BIN/S-1-5-21-1/$RQ3A1B2.xlsx",
            "file $RECYCLE.BIN/S-1-5-21-1/$RQ3A1B2.xlsx",
            "text $RECYCLE.BIN/S-1-5-21-2/desktop.ini: dwhit07 (UTF-8)",
            "extra $RECYCLE.BIN/S-1-5-21-3: a link",
            "extra System Volume Information/notes.txt",
            "extra System Volume Information/tracking",
        ]
        assert bundle_check.windows_folder_problems(drive / "System Volume Information") == [
            "extra System Volume Information/notes.txt", "extra System Volume Information/tracking"]
        # in a build folder, which is copied whole, they are folders like any other
        lines = bundle_check.check(drive, drive=False)
        assert "extra $RECYCLE.BIN" in lines and "extra System Volume Information" in lines
        assert "file $RECYCLE.BIN/S-1-5-21-1/$RQ3A1B2.xlsx" in lines
    finally:
        os.rmdir(link)                                       # the link only
    (drive / "$RECYCLE.BIN" / "S-1-5-21-1" / "$RQ3A1B2.xlsx").unlink()
    (drive / "$RECYCLE.BIN" / "S-1-5-21-2" / "desktop.ini").write_bytes(b"")
    assert bundle_check.windows_folder_problems(drive / "$RECYCLE.BIN") == []
    assert sorted(p.name for p in elsewhere.iterdir()) == ["Q3 notes.txt"]          # what the link pointed at


@pytest.mark.parametrize("text, expected", [("E:\\", True), ("e:/", True), ("\\\\server\\share\\", True),
                                            ("E:\\SAM Daybook", False), ("C:\\Users\\x\\AppData\\Local\\Temp\\o", False)])
def test_the_top_of_a_drive_is_told_from_the_path(text, expected):
    """Without drive=, the check reads Windows' two folders as Windows keeps them only at the top of a drive."""
    assert bundle_check.drive_root(text) is expected


def test_a_named_stream_is_reported(tmp_path, monkeypatch):
    """robocopy and Python's copy2 carry named streams along, and Explorer does not show them: on this PC the DLP
    agent tags files with one. Any named stream on a file or a folder is a problem; the download mark is motw."""
    make_minimal_bundle(tmp_path)
    plant(tmp_path, stream("SAM Daybook/web/index.html", "notes", "Dana Whitlock, Q3 renewals".encode("utf-16-le")),
          stream("SAM Daybook/runtime", "sec.endpointdlp", b"<dlp/>"), motw("Start here.txt"))
    assert bundle_check.check(tmp_path) == [
        "stream SAM Daybook/runtime:sec.endpointdlp",
        "stream SAM Daybook/web/index.html:notes",
        "motw Start here.txt",
    ]
    assert bundle_check.named_streams(tmp_path / "Start here.txt") == ["Zone.Identifier"]
    assert bundle_check.named_streams(tmp_path / "SAM Daybook" / "daybook") == []
    # a drive that keeps no streams (FAT, exFAT) has none to look for
    monkeypatch.setattr(bundle_check, "streams_kept", lambda root: False)
    assert bundle_check.check(tmp_path) == []


def test_a_file_that_is_not_the_one_the_manifest_lists_is_changed(tmp_path):
    """MANIFEST.json holds the size and SHA-256 of every file, the two at the top included: a file edited after the
    build (notes typed into Start here, a page changed on the drive, a program replaced) is not the file that was
    checked, even when its size is the same."""
    make_minimal_bundle(tmp_path)
    (tmp_path / "Start here.txt").write_bytes(MINIMAL["Start here.txt"] + b"My notes: call the rep at 2\r\n")
    index = tmp_path / "SAM Daybook" / "web" / "index.html"
    index.write_bytes(index.read_bytes().replace(b"SAM", b"BAM"))       # the same size
    (tmp_path / "SAM Daybook" / "runtime" / "pythonw.exe").write_bytes(b"MZ")
    assert bundle_check.check(tmp_path) == [
        "changed SAM Daybook/runtime/pythonw.exe: not the file MANIFEST.json lists",
        "changed SAM Daybook/web/index.html: not the file MANIFEST.json lists",
        "changed Start here.txt: not the file MANIFEST.json lists",
    ]


def test_a_manifest_without_sizes_hashes_or_the_top_files_lists_nothing(tmp_path):
    make_minimal_bundle(tmp_path)
    manifest = tmp_path / "SAM Daybook" / "MANIFEST.json"
    listing = json.loads(manifest.read_text(encoding="utf-8"))
    assert [entry["path"] for entry in listing["top"]] == list(bundle_check.TOP_FILES)
    for broken in ({"files": listing["files"]},
                   {"files": listing["files"], "top": listing["top"][:1]},
                   {"files": listing["files"], "top": listing["top"] + listing["top"][:1]},
                   {"files": [dict(entry, sha256="0" * 63) for entry in listing["files"]], "top": listing["top"]},
                   {"files": [{"path": entry["path"]} for entry in listing["files"]], "top": listing["top"]},
                   {"files": listing["files"] + listing["files"][:1], "top": listing["top"]}):
        manifest.write_text(json.dumps(broken), encoding="utf-8")
        lines = bundle_check.check(tmp_path)
        assert len(lines) == 1 and lines[0].startswith("missing SAM Daybook/MANIFEST.json: no list of files in it ("), \
            (broken, lines)


def test_names_and_empty_folders_are_checked_too(tmp_path):
    """A name can carry what a file must not: each file and folder name is read for FORBIDDEN_TEXT. A folder under
    SAM Daybook with nothing in it is extra, since MANIFEST.json lists files only."""
    make_minimal_bundle(tmp_path)
    plant(tmp_path, "SAM Daybook/web/dwhit07 notes/q3.txt", "SAM Daybook/web/Whitlock renewals.txt")
    (tmp_path / "SAM Daybook" / "web" / "Dana Whitlock").mkdir()
    (tmp_path / "SAM Daybook" / "web" / "empty" / "deeper").mkdir(parents=True)
    list_in_manifest(tmp_path)
    assert bundle_check.check(tmp_path) == [
        "text SAM Daybook/MANIFEST.json: dwhit07 (UTF-8)",                # the names it lists
        "text SAM Daybook/MANIFEST.json: Whitlock (UTF-8)",
        "text SAM Daybook/web/Dana Whitlock: Dana Whitlock (in its name)",
        "text SAM Daybook/web/Dana Whitlock: Whitlock (in its name)",
        "extra SAM Daybook/web/Dana Whitlock: a folder with nothing in it",
        "text SAM Daybook/web/dwhit07 notes: dwhit07 (in its name)",
        "extra SAM Daybook/web/empty/deeper: a folder with nothing in it",
        "text SAM Daybook/web/Whitlock renewals.txt: Whitlock (in its name)",
    ]


@pytest.mark.parametrize("name", ["daybook.db-journal", "notes.sqlite3", "Renewals.xls", "export.csv", "brief.docx",
                                  "memo.doc", "deck.pptx", "contract.pdf", "thread.msg", "reply.eml", "daybook.bak",
                                  "backup.zip", "Coming_Up.md", "CLAUDE.md", "usb_pin_snapshot.json",
                                  "pre_pin_2026-11-06.json"])
def test_more_kinds_of_notes_never_travel(tmp_path, name):
    """Files the app, the pin or daily work leave: never on the drive, even when MANIFEST.json lists them."""
    make_minimal_bundle(tmp_path)
    plant(tmp_path, f"SAM Daybook/web/{name}")
    list_in_manifest(tmp_path)
    assert bundle_check.check(tmp_path) == [f"file SAM Daybook/web/{name}"]


def test_the_manifest_is_the_list_of_what_may_travel(tmp_path):
    make_minimal_bundle(tmp_path)
    manifest = tmp_path / "SAM Daybook" / "MANIFEST.json"
    listing = json.loads(manifest.read_text(encoding="utf-8"))
    listing["files"].append({"path": "daybook/app.py", "bytes": 1, "sha256": "0" * 64})
    manifest.write_text(json.dumps(listing), encoding="utf-8")
    assert bundle_check.check(tmp_path) == ["missing SAM Daybook/daybook/app.py: listed in MANIFEST.json"]
    # a manifest with no list of files: one line, not one per file under SAM Daybook
    manifest.write_text("not a list of files", encoding="utf-8")
    plant(tmp_path, "SAM Daybook/web/notes.txt")
    lines = bundle_check.check(tmp_path)
    assert len(lines) == 1 and lines[0].startswith("missing SAM Daybook/MANIFEST.json: no list of files in it (")
    manifest.unlink()
    assert bundle_check.check(tmp_path) == ["missing SAM Daybook/MANIFEST.json"]


def test_a_folder_named_like_a_drive_file_is_extra(tmp_path):
    """Only the SAM Daybook folder may hold files at the top: a folder named Start here.txt is not the file."""
    make_minimal_bundle(tmp_path)
    (tmp_path / "Start here.txt").unlink()
    plant(tmp_path, "Start here.txt/Renewal notes.docx")
    assert bundle_check.check(tmp_path) == ["extra Start here.txt", "file Start here.txt/Renewal notes.docx",
                                            "missing Start here.txt"]


def test_a_link_is_reported_and_not_followed(tmp_path):
    """robocopy copies what a link points at, so a link in a build folder would carry that folder to the drive."""
    import _winapi
    drive = make_minimal_bundle(tmp_path / "drive")
    elsewhere = tmp_path / "Elsewhere"
    plant(elsewhere, "Q3 notes.xlsx")
    (elsewhere / "plan.txt").write_text("C:\\Users\\dwhit07\\Desktop", encoding="utf-8")
    link = drive / "SAM Daybook" / "web" / "vendors"
    _winapi.CreateJunction(str(elsewhere), str(link))
    try:
        assert bundle_check.check(drive) == ["extra SAM Daybook/web/vendors: a link"]
    finally:
        os.rmdir(link)                                       # the link only


def test_a_file_that_cannot_be_read_is_a_problem(tmp_path, monkeypatch):
    make_minimal_bundle(tmp_path)
    read = bundle_check.read_file

    def held_open(path):
        if Path(path).name == "index.html":
            raise PermissionError(13, "The process cannot access the file")
        return read(path)

    monkeypatch.setattr(bundle_check, "read_file", held_open)
    assert bundle_check.check(tmp_path) == [
        "text SAM Daybook/web/index.html: could not read it (The process cannot access the file)"]


def test_main_prints_each_problem_and_a_count(tmp_path, capsys):
    make_minimal_bundle(tmp_path)
    assert bundle_check.main([str(tmp_path)]) == 0
    assert capsys.readouterr().out.splitlines() == ["8 files checked, 0 problems"]
    plant(tmp_path, "SAM Daybook/web/notes.txt")
    assert bundle_check.main([str(tmp_path)]) == 1
    assert capsys.readouterr().out.splitlines() == ["extra SAM Daybook/web/notes.txt", "9 files checked, 1 problem"]
    assert bundle_check.main([str(tmp_path / "no such folder")]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert lines == [f"missing {rel}" for rel in bundle_check.REQUIRED] + ["0 files checked, 8 problems"]
