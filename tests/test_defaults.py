"""New-install defaults: a new database has no personal paths, no name and no seed topics.

A copy that relied on older code defaults keeps them as stored settings rows (scripts/pin_settings.py), so
the code defaults can be blank. The fresh_* fixtures are a new user's first launch: every source path "",
no name, no seed topics. Nothing here opens a network path: a UNC path is checked as text.
"""
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from daybook import app, categories, config, mirror, people, places
from daybook.__main__ import PORT_TRIES
from daybook.jobs import Jobs
from tests import builders

ROOT = Path(__file__).resolve().parent.parent


def load_script(name: str):
    """scripts/<name>.py loaded by its path, as test_launcher.load_setup_acceptance does."""
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# The builder's private terms, which bundle_check looks for on the drive (private_terms.txt; none without that file),
# and the made-up company of the fixtures (scripts/demo/company.json, tests/builders.py, scripts/fe_mocks.py): its
# user, its people and their surnames, and a mail subject. The app's own files hold none of them: their examples
# use other made-up names, like Pat Lee, Dana Cruz and Robin Hale.
FORBIDDEN = load_script("bundle_check").FORBIDDEN_TEXT + ("Dana Whitlock", "Whitlock")
FORBIDDEN += ("Caleb Nwosu", "Hannah Lindqvist", "Bram de Vries", "Lindqvist", "de Vries")
FORBIDDEN += ("Priya Raman", "Raman", "Ingrid Solheim", "Tomas Reyes", "Reyes", "Joon-ho")
FORBIDDEN += ("Quillstream Renewal.eml",)
PATH_ERROR = "Vendors folder: use a full path that starts with a drive letter, like C:\\Notes, or a network path."
NAME_AND_PATHS = config.PATH_KEYS + ("user_name",)
WEB_TEXT = (".js", ".css", ".html")           # web\ also carries two icons, which are not text


def shipped_files() -> List[Path]:
    """Text files a USB bundle carries: daybook\\*.py, the page, scripts and styles in web\\,
    Start SAM Daybook.cmd, and every file in usb\\ (they go at the top of the drive)."""
    web = sorted(p for p in (ROOT / "web").rglob("*") if p.suffix in WEB_TEXT)
    usb = sorted(p for p in (ROOT / "usb").iterdir() if p.is_file())
    return sorted((ROOT / "daybook").rglob("*.py")) + web + [ROOT / "Start SAM Daybook.cmd"] + usb


# ---------------------------------------------------------------------------
# defaults and the files that ship
# ---------------------------------------------------------------------------

def test_defaults_carry_no_personal_paths_or_name():
    assert all(config.DEFAULT_SETTINGS[k] == "" for k in config.PATH_KEYS)
    assert config.DEFAULT_SETTINGS["user_name"] == ""


def test_shipped_python_names_no_personal_paths():
    files = shipped_files()
    assert ROOT / "daybook" / "config.py" in files and ROOT / "web" / "index.html" in files
    assert ROOT / "web" / "js" / "views" / "settings.js" in files and ROOT / "web" / "css" / "pages.css" in files
    assert [(str(f.relative_to(ROOT)), s) for f in files for s in FORBIDDEN if s in f.read_text("utf-8")] == []


def test_the_shipped_files_are_every_file_in_usb(tmp_path, monkeypatch):
    """usb\\ is read whole, so a file added there later for the top of the drive is checked too."""
    for folder in ("daybook", "web", "usb"):
        (tmp_path / folder).mkdir()
    names = ["Read me first.txt", "Set up SAM Daybook.cmd", "Start here.txt"]
    for name in names:
        (tmp_path / "usb" / name).write_text("", encoding="utf-8")
    monkeypatch.setitem(globals(), "ROOT", tmp_path)
    assert [f.name for f in shipped_files() if f.parent == tmp_path / "usb"] == names


def test_start_here_is_short_and_plain():
    """usb\\Start here.txt, the one page a recipient reads first: CRLF, at most 400 words, no em dash, and it names
    Set up, Quit, that the app needs no Claude, and Settings; and, since someone may get a .zip from a download
    link, Extract All."""
    text = (ROOT / "usb" / "Start here.txt").read_bytes().decode("utf-8")
    assert "\r\n" in text and len(text.split()) <= 400 and "\u2014" not in text
    for phrase in ("Set up SAM Daybook", "Quit SAM Daybook", "works fully without Claude", "Settings", "Extract All"):
        assert phrase in text


# The line after Set it up's steps, and the update
START_HERE_UNSIGNED = ('SAM Daybook is not signed, so Windows may show "Windows protected your PC". If you downloaded it '
                       'from the SAM Daybook download page, choose More info, then Run anyway.')
START_HERE_UPDATE = "To update, quit SAM Daybook and run Set up from the new version. Your notes stay."


def test_start_here_says_the_app_is_not_signed_and_how_to_update():
    """Someone may not know who shared SAM Daybook: after the 5 steps, Start here says it is not signed
    and when to choose Run anyway, and it says how to update (tests/test_install.py shows an update keeps the notes)."""
    lines = (ROOT / "usb" / "Start here.txt").read_bytes().decode("ascii").split("\r\n")
    steps = lines.index("Set it up")
    assert [line[:2] for line in lines[steps + 1:steps + 6]] == ["1.", "2.", "3.", "4.", "5."]
    assert lines[steps + 6:steps + 8] == ["", START_HERE_UNSIGNED] and START_HERE_UPDATE in lines


# Once SAM Daybook is removed, Settings is gone, so the removal line says where
# the folder Claude reads is by default: the first-run card's ticked suggestion, Documents\SAM Daybook (app.setup_card)
START_HERE_REMOVED = ("Your notes stay in %LOCALAPPDATA%\\SAM Daybook and the folder Claude reads "
                      "(Documents\\SAM Daybook by default) until you delete them.")
START_HERE_ADDRESS_BAR = "- Paste a folder above into File Explorer's address bar."


def test_start_here_says_where_the_folder_claude_reads_is():
    """The folder Claude reads holds a copy of every note (private lines too, by default) and the database copies in
    _backups, so the removal line names it with its default place; the last line says how to open a folder above."""
    lines = (ROOT / "usb" / "Start here.txt").read_bytes().decode("ascii").split("\r\n")
    removal = [line for line in lines if line.startswith("- To remove SAM Daybook: ")]
    assert len(removal) == 1 and removal[0].endswith(START_HERE_REMOVED)
    assert f"(Documents\\{places.APP_FOLDER} by default)" in START_HERE_REMOVED
    assert [line for line in lines if line][-1] == START_HERE_ADDRESS_BAR


def test_no_shipped_sentence_sends_someone_to_the_person_who_gave_it():
    """Start here, Set up and the launcher never send a stranger to "the person who gave you"."""
    assert [str(f.relative_to(ROOT)) for f in shipped_files() if "gave you" in f.read_text("utf-8")] == []


def test_defaults_assume_no_organization():
    """A new install links no ServiceNow, counts its fiscal year from January, and names no organization (People
    shows Internal)."""
    keys = ("servicenow_base_url", "fiscal_year_start_month", "organization_name")
    assert {k: config.DEFAULT_SETTINGS[k] for k in keys} == dict(zip(keys, ("", 1, "")))


# ---------------------------------------------------------------------------
# No organization in what ships
# ---------------------------------------------------------------------------

# SAM Daybook names no organization: no file that ships says the fixtures' made-up company in any casing, comments
# and docstrings too (a .zip carries the source, and its bytecode keeps docstrings). An exception is one exact string
# in one file, as many times as given; the app has none, and the planted-word test below shows how one counts.
ORG_WORD = "larkfield"
ORG_EXCEPTIONS: Dict[Tuple[str, str], int] = {}


def every_shipped_file(root: Path) -> List[Path]:
    """Every file in daybook\\, web\\ and usb\\, of any type (bytecode folders aside: the build compiles its own from
    the commit), and Start SAM Daybook.cmd."""
    found = [p for folder in ("daybook", "web", "usb") for p in sorted((root / folder).rglob("*"))
             if p.is_file() and "__pycache__" not in p.relative_to(root).parts]
    return found + [p for p in [root / "Start SAM Daybook.cmd"] if p.is_file()]


def org_hits(root: Path, exceptions: Optional[Dict[Tuple[str, str], int]] = None) -> List[Tuple[str, int]]:
    """(file, n) for each shipped file that says ORG_WORD n times beyond its exceptions. An exception counts only in
    its own file and only as many times as given, so one more of it is a hit too."""
    exceptions = ORG_EXCEPTIONS if exceptions is None else exceptions
    hits = []
    for path in every_shipped_file(root):
        rel = path.relative_to(root).as_posix()
        text = path.read_bytes().decode("latin-1").lower()          # any file, a character per byte; the word is ASCII
        n = text.count(ORG_WORD)
        for (where, allowed), times in exceptions.items():
            if where == rel:
                n -= min(text.count(allowed.lower()), times) * allowed.lower().count(ORG_WORD)
        if n:
            hits.append((rel, n))
    return hits


def test_no_shipped_file_names_the_fixture_organization():
    files = {p.relative_to(ROOT).as_posix() for p in every_shipped_file(ROOT)}
    assert {"daybook/people.py", "web/js/views/people.js", "web/icons/daybook.ico", "usb/Start here.txt",
            "Start SAM Daybook.cmd"} <= files
    assert org_hits(ROOT) == []


def test_the_organization_exceptions_stay_exactly_as_narrow():
    """Each exception is there exactly as many times as given, in its own file, and holds the word once."""
    for (where, allowed), times in ORG_EXCEPTIONS.items():
        assert (ROOT / where).read_text(encoding="utf-8").count(allowed) == times, (where, allowed)
        assert allowed.lower().count(ORG_WORD) == 1


def test_the_organization_check_finds_a_planted_word(tmp_path):
    def plant(rel: str, data) -> None:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))

    exceptions = {("daybook/config.py", "Larkfield_People_TEST.md"): 2,
                  ("daybook/people.py", 'EXAMPLE_ORG = "Larkfield"'): 1}
    plant("daybook/config.py", 'A = "Larkfield_People_TEST.md"\nB = "Larkfield_People_TEST.md"\n')
    plant("daybook/people.py", 'EXAMPLE_ORG = "Larkfield"\n')
    plant("daybook/__pycache__/people.cpython-312.pyc", b"Larkfield docstrings in bytecode the build makes again")
    assert org_hits(tmp_path, exceptions) == []
    plant("daybook/config.py", 'A = "Larkfield_People_TEST.md"\nB = "Larkfield_People_TEST.md"\n'
                               'C = "Larkfield_People_TEST.md"  # a third\n')
    plant("daybook/people.py", '"""Larkfield colleagues."""\nEXAMPLE_ORG = "Larkfield"\n')
    plant("daybook/dates.py", '# larkfield fiscal year\nEXAMPLE_ORG = "Larkfield"\n')    # an exception in another file
    plant("web/js/x.js", "// LARKFIELD\n")
    plant("web/icons/x.ico", b"\x00\x01lArKfIeLd\x00")
    plant("usb/Start here.txt", "Ask Larkfield IT.\r\n")
    plant("Start SAM Daybook.cmd", "rem larkfield\r\n")
    assert org_hits(tmp_path, exceptions) == [("daybook/config.py", 1), ("daybook/dates.py", 2),
                                              ("daybook/people.py", 1), ("web/icons/x.ico", 1), ("web/js/x.js", 1),
                                              ("usb/Start here.txt", 1), ("Start SAM Daybook.cmd", 1)]


def test_a_fresh_profile_is_a_recipients_first_launch(fresh_ctx):
    assert {k: fresh_ctx.settings.get(k) for k in NAME_AND_PATHS} == dict.fromkeys(NAME_AND_PATHS, "")
    assert fresh_ctx.profile.seed_topics == ()


# ---------------------------------------------------------------------------
# seeds
# ---------------------------------------------------------------------------

def test_a_new_database_seeds_no_topics(fresh_ctx):
    assert categories.first_run(fresh_ctx)["topics"] == []


def test_the_acceptance_profile_still_seeds_six_topics():
    assert len(config.acceptance_profile().seed_topics) == 6
    assert config.acceptance_profile().seed_topics == config.ACCEPTANCE_SEED_TOPICS


def test_the_acceptance_profile_has_a_made_up_name():
    """So its Today opens on the note, as before the defaults went blank, and not on the first-run card."""
    name = config.acceptance_profile().default_settings()["user_name"]
    assert name.strip() and not any(s in name for s in FORBIDDEN)
    assert config.DEFAULT_SETTINGS["user_name"] == ""                    # a new database still has no name


def test_people_seeded_waits_for_a_people_source(fresh_ctx):
    Jobs(fresh_ctx)._startup_people()
    assert not fresh_ctx.settings.is_stored("people_seeded")


def test_the_people_seed_counts_the_sources_it_read(ctx):
    assert people.seed(ctx)["sources_read"] == 2
    Path(ctx.settings.get("people_seed_path")).unlink()
    assert people.seed(ctx)["sources_read"] == 1                       # the contract matrix still counts
    Path(ctx.settings.get("matrix_path")).unlink()
    assert people.seed(ctx)["sources_read"] == 0


def test_setting_a_people_file_where_none_was_seeds_people(fresh_client, fresh_ctx, tmp_path):
    # no jobs in tests: the background seed runs inline
    assert fresh_client.patch("/api/settings", json={"matrix_path": str(tmp_path / "gone.xlsx")}).status_code == 200
    assert not fresh_ctx.settings.is_stored("people_seeded")           # nothing was read
    core = tmp_path / "people.md"
    core.write_text(builders.CORE_MD, encoding="utf-8")
    assert fresh_client.patch("/api/settings", json={"people_seed_path": str(core)}).status_code == 200
    assert fresh_ctx.settings.get("people_seeded") is True
    assert people.find_by_name(fresh_ctx, "Amara Diallo") is not None


def test_changing_a_people_file_that_was_set_does_not_seed(client, ctx, tmp_path):
    other = tmp_path / "other.md"
    other.write_text(builders.CORE_MD, encoding="utf-8")
    assert client.patch("/api/settings", json={"people_seed_path": str(other)}).status_code == 200
    assert people.list_people(ctx) == [] and not ctx.settings.is_stored("people_seeded")


# ---------------------------------------------------------------------------
# path settings
# ---------------------------------------------------------------------------

def test_paths_need_a_drive_letter_or_a_network_share(fresh_client):
    assert fresh_client.patch("/api/settings", json={"vendors_root": "\\Vendors"}).status_code == 400
    known = fresh_client.get("/api/settings").json()["settings"]          # UNC checked as text: no network access
    assert app.clean_setting("vendors_root", r"\\server\share\Vendors", known) == r"\\server\share\Vendors"


def test_a_path_can_be_cleared_and_a_bad_one_says_how_to_fix_it(fresh_client):
    known = fresh_client.get("/api/settings").json()["settings"]
    assert app.clean_setting("tracker_path", '  ""  ', known) == ""          # Clear, or a quoted blank
    r = fresh_client.patch("/api/settings", json={"vendors_root": "C:Vendors"})   # a drive, not a full path
    assert r.status_code == 400 and r.json()["error"] == PATH_ERROR


# ---------------------------------------------------------------------------
# generated files
# ---------------------------------------------------------------------------

def test_files_written_without_a_name_say_daily_notes(fresh_ctx):
    assert "Generated by SAM Daybook from daily notes;" in mirror.render_open_tasks(fresh_ctx)


def test_help_examples_use_made_up_people_and_topics(fresh_ctx):
    text = mirror.how_to_text(fresh_ctx) + mirror.readme_text(fresh_ctx)
    assert "wait:[Pat Lee]" in text and not any(n in text for n in ("Priya Raman", "Caleb Nwosu", "Cloud Suite"))
    assert "@[Team meetings]" in text and "waiting on Pat Lee" in text


# ---------------------------------------------------------------------------
# developer scripts
# ---------------------------------------------------------------------------

def test_acceptance_run_never_touches_the_real_profiles_stored_paths(ctx, monkeypatch, tmp_path):
    vendors = tmp_path / "Elsewhere" / "Vendors"
    ctx.settings.set("vendors_root", str(vendors))
    # the real profile is a temp one here: blank defaults, and the ctx fixture's database
    real = config.Profile("real", ctx.profile.root, ctx.profile.data_dir, ctx.profile.logs_dir, {})
    monkeypatch.setattr(config, "real_profile", lambda: real)
    acceptance_run = load_script("acceptance_run")
    never = {acceptance_run.norm_path(p) for p in acceptance_run.paths_never_touch()}
    assert acceptance_run.norm_path(vendors) in never
    assert acceptance_run.norm_path(Path.cwd()) not in never          # a blank path adds nothing, not "."


def smoke_scripts(monkeypatch):
    """fe_real_smoke and fe_fresh_smoke loaded by their paths. fe_fresh_smoke imports from the fe_real_smoke loaded
    here, and the folder it puts first in sys.path is taken out again after the test."""
    monkeypatch.setattr(sys, "path", list(sys.path))
    real = load_script("fe_real_smoke")
    monkeypatch.setitem(sys.modules, "fe_real_smoke", real)
    return real, load_script("fe_fresh_smoke")


def test_real_smoke_names_ports_to_pick_that_nothing_else_uses(monkeypatch, capsys):
    """When its port is busy, fe_real_smoke.py names a range of ports to pick from, and so does
    fe_fresh_smoke.py, also when it refuses a port of an app in use. None of them is a port of
    the apps in use (8765, 8766, and 8770 with the 9 after it that the launcher tries), nor one another run uses by
    default: fe_real_smoke's 8797, fe_fresh_smoke's 8798, custom_profile's 8799, build_usb's smoke 8823, and
    test_api's real server on 8781."""
    kept = {8765, 8766, 8781, 8797, 8798, 8799, 8823} | set(range(8770, 8770 + PORT_TRIES))
    for script in smoke_scripts(monkeypatch):
        monkeypatch.setattr(script, "port_free", lambda port: False)          # contacts no port
        for port in ("8797", "8770"):                                        # in use; an app in use
            assert script.main(["--port", port]) == 2
            found = re.search(r"pick another with --port \((\d+) to (\d+)\)\.", capsys.readouterr().out)
            assert found and int(found[1]) < int(found[2]), (script.__name__, port)
            assert sorted(kept & set(range(int(found[1]), int(found[2]) + 1))) == [], (script.__name__, port)


def test_real_smoke_refuses_the_ports_of_the_apps_in_use_without_contacting_them(monkeypatch, capsys):
    """fe_real_smoke.py refuses 8765, 8766 and 8770 (the apps in use), as fe_fresh_smoke.py does
    with the same REFUSED_PORTS, before it looks whether the port is free, so it never opens a connection to one."""
    def contacted(port):
        raise AssertionError(f"port_free({port}) was called")
    real, fresh = smoke_scripts(monkeypatch)
    for script in (real, fresh):
        monkeypatch.setattr(script, "port_free", contacted)
        for port in (8765, 8766, 8770):
            assert script.main(["--port", str(port)]) == 2, (script.__name__, port)
            said = capsys.readouterr().out
            assert said.startswith(f"Port {port} belongs to an app in use; "), (script.__name__, port, said)
    assert real.REFUSED_PORTS == (8765, 8766, 8770) and fresh.REFUSED_PORTS is real.REFUSED_PORTS
