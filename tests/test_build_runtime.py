"""scripts/build_runtime.py and requirements.lock: the portable Python that travels beside the app.

The runtime is a copy of the Python that the dev venv was made from (sys.base_prefix), trimmed to what the app
needs, plus the runtime packages of requirements.txt, copied from the venv by their RECORD files.
requirements.lock pins those 16 packages. The build tests share one runtime (about 40 MB, built in a few seconds),
made in pytest's temp folder and deleted when they are done; they run its python.exe with no console window.
Nothing is downloaded or installed, and nothing is written outside pytest's temp folders.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import stat
import subprocess
import time
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parent.parent
LOCK = ROOT / "requirements.lock"
ROOT_FILES = {"python.exe", "pythonw.exe", "python3.dll", "python312.dll", "vcruntime140.dll", "vcruntime140_1.dll",
              "LICENSE.txt"}
LEFT_OUT_OF_LIB = {"test", "tkinter", "idlelib", "turtledemo", "ensurepip", "venv", "lib2to3", "pydoc_data",
                   "unittest", "turtle.py"}

# Run by the built runtime's python.exe: isolated mode (from python312._pth), an fts5 table, and whether daybook
# can be imported (it cannot: neither PYTHONPATH nor the current folder, which holds daybook, is on its path).
CHECK = "\n".join([
    "import importlib.util, sqlite3, sys",
    "print(f'isolated={sys.flags.isolated}')",
    "sqlite3.connect(':memory:').execute('create virtual table t using fts5(x)')",
    "print('fts5=ok')",
    "print('daybook=' + ('found' if importlib.util.find_spec('daybook') else 'missing'))",
])

# Where the runtime finds fastapi, and its whole module search path.
WHERE = "\n".join([
    "import fastapi, sys",
    "print('fastapi=' + fastapi.__file__)",
    "print('path=' + ';'.join(sys.path))",
])

# Imports the modules named after the folder given first (this repo), as the app does at start.
IMPORT_ALL = "\n".join([
    "import importlib, sys",
    "sys.path.insert(0, sys.argv[1])",
    "for name in sys.argv[2:]:",
    "    importlib.import_module(name)",
    "print('imported', len(sys.argv) - 2)",
])


def load_build_runtime():
    spec = importlib.util.spec_from_file_location("build_runtime", ROOT / "scripts" / "build_runtime.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_runtime = load_build_runtime()


def run(args, **kwargs) -> subprocess.CompletedProcess:
    """A child process from the repo folder with no console window (LOCALAPPDATA is conftest's temp folder)."""
    return subprocess.run([str(a) for a in args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                          timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **kwargs)


def remove_tree(path: Path) -> None:
    """Delete a folder this module made, clearing read-only marks, with a few tries while antivirus or the indexer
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


def fake_dist(site: Path, name: str, version: str, *requires: str) -> None:
    """An installed distribution with only METADATA, enough for importlib.metadata to find it and its requirements."""
    info = site / f"{name.replace('-', '_')}-{version}.dist-info"
    info.mkdir(parents=True)
    lines = ["Metadata-Version: 2.1", f"Name: {name}", f"Version: {version}"]
    lines += [f"Requires-Dist: {req}" for req in requires]
    (info / "METADATA").write_text("\n".join(lines) + "\n", encoding="utf-8")


def locked() -> dict:
    return dict(line.split("==") for line in LOCK.read_text(encoding="utf-8").split())


# ---------------------------------------------------------------------------
# requirements.lock and the runtime closure
# ---------------------------------------------------------------------------

def test_the_lock_matches_the_runtime_closure():
    assert build_runtime.lock_problems(build_runtime.runtime_closure(ROOT / "requirements.txt"), LOCK) == []


def test_the_closure_has_no_developer_packages():
    names = set(build_runtime.runtime_closure(ROOT / "requirements.txt"))
    assert len(names) == 16 and not names & {"pytest", "playwright", "pip", "pygments", "httpx", "colorama"}


def test_markers_and_extras_decide_the_closure(tmp_path, monkeypatch):
    # fake-posix and fake-old are not installed: following either would raise PackageNotFoundError
    site = tmp_path / "site"
    fake_dist(site, "fake-app", "1.0", "fake_base>=2", 'fake-posix; sys_platform != "win32"',
              'fake-old; python_version < "3.11"', 'fake-plus; extra == "plus"')
    fake_dist(site, "fake-base", "2.0")
    fake_dist(site, "fake-plus", "3.0")
    monkeypatch.syspath_prepend(str(site))
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("# what the app needs\nFake_App>=1  # the app\n\n", encoding="utf-8")
    assert list(build_runtime.runtime_closure(requirements)) == ["fake-app", "fake-base"]
    requirements.write_text("fake-app[plus]\nfake-dev; sys_platform == 'linux'\n", encoding="utf-8")
    closure = build_runtime.runtime_closure(requirements)
    assert list(closure) == ["fake-app", "fake-base", "fake-plus"] and closure["fake-plus"].version == "3.0"


def test_lock_problems_name_each_difference(tmp_path):
    closure = build_runtime.runtime_closure(ROOT / "requirements.txt")
    click, uvicorn = closure["click"].version, closure["uvicorn"].version
    lines = [line for line in LOCK.read_text(encoding="utf-8").split() if not line.startswith("click==")]
    lines = [line.replace(f"uvicorn=={uvicorn}", "uvicorn==0.0.1") for line in lines]
    lines += ["colorama==0.4.6", "fastapi>=0.115", "idna==3.20"]           # lines 16, 17 and 18
    lock = tmp_path / "requirements.lock"
    lock.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert build_runtime.lock_problems(closure, lock) == [
        "requirements.lock line 17 is not name==version: fastapi>=0.115",
        "requirements.lock line 18 pins idna a second time",
        f"click=={click} is needed at run time but is not in requirements.lock",
        f"uvicorn: requirements.lock pins 0.0.1, but {uvicorn} is installed",
        "colorama==0.4.6 is in requirements.lock but is not needed at run time",
    ]


# ---------------------------------------------------------------------------
# refusals: nothing is written
# ---------------------------------------------------------------------------

def test_an_existing_out_folder_is_refused_and_left_alone(tmp_path, capsys):
    out = tmp_path / "runtime"
    out.mkdir()
    (out / "notes.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(FileExistsError):
        build_runtime.build_runtime(out)
    assert build_runtime.main(["--out", str(out)]) == 2
    assert f"{out} already exists" in capsys.readouterr().out
    assert [p.name for p in out.iterdir()] == ["notes.txt"]
    assert (out / "notes.txt").read_text(encoding="utf-8") == "keep"


def test_an_out_inside_the_python_it_copies_or_this_app_is_refused(tmp_path, monkeypatch):
    """A slip in typing --out could put about 40 MB into the base Python, into the venv the packages come from (the
    Python the app and its tests run on), or into a copy of SAM Daybook: this app folder, or another one, like the
    copy in use beside a worktree. There a runtime folder becomes the Python that Start SAM Daybook.cmd and the
    shortcuts start (shortcuts.pythonw_path). Refused before anything is written, links followed. Stand-ins for all
    of them, in temp: the first call has no venv argument, as the unfixed builder had."""
    base, app, other = tmp_path / "Python312", tmp_path / "app", tmp_path / "sam-daybook"
    venv, link = app / ".venv", tmp_path / "link to web"
    for folder in (base, venv, other / "daybook", other / "web"):
        folder.mkdir(parents=True)
        (folder / "kept.txt").write_bytes(b"x")
    (other / "daybook" / "__init__.py").write_bytes(b"")     # any folder with this is a copy of SAM Daybook
    monkeypatch.setattr(build_runtime, "ROOT", app)
    import _winapi
    _winapi.CreateJunction(str(other / "web"), str(link))      # a link into the other copy
    before = sorted(tmp_path.rglob("*"))
    try:
        with pytest.raises(RuntimeError) as refused:
            build_runtime.build_runtime(base / "runtime", base=base)
        assert str(refused.value) == (f"--out {base / 'runtime'} is inside {base}, the Python it copies. Pick a "
                                      "folder outside it.")
        for out, inside, what in ((base / "Lib" / "rt", base, "the Python it copies"),
                                  (venv / "runtime", venv, "the venv its packages come from"),
                                  (venv, venv, "the venv its packages come from"),
                                  (app / "runtime", app, "this app's folder"),
                                  (other / "runtime", other, "another copy of SAM Daybook"),
                                  (other / "web" / "runtime", other, "another copy of SAM Daybook"),
                                  (other, other, "another copy of SAM Daybook"),
                                  (link / "runtime", other, "another copy of SAM Daybook")):
            with pytest.raises(RuntimeError) as refused:
                build_runtime.build_runtime(out, base=base, venv=venv)
            assert str(refused.value) == f"--out {out} is inside {inside}, {what}. Pick a folder outside it."
        assert sorted(tmp_path.rglob("*")) == before
    finally:
        os.rmdir(link)                                        # the link only
        for folder in (base / "runtime", other / "runtime", other / "web" / "runtime"):
            remove_tree(folder)                               # what the unfixed builder made there, if anything


def test_a_venv_that_differs_from_the_lock_builds_nothing(tmp_path, monkeypatch, capsys):
    click = build_runtime.runtime_closure(ROOT / "requirements.txt")["click"].version
    lock = tmp_path / "requirements.lock"
    lock.write_text("\n".join(line for line in LOCK.read_text(encoding="utf-8").split()
                              if not line.startswith("click==")) + "\n", encoding="utf-8")
    monkeypatch.setattr(build_runtime, "LOCK", lock)
    out = tmp_path / "out" / "runtime"
    assert build_runtime.main(["--out", str(out)]) == 2
    assert f"click=={click} is needed at run time but is not in requirements.lock" in capsys.readouterr().out
    assert not (tmp_path / "out").exists()


def test_the_runtime_carries_no_named_streams(tmp_path):
    """On this PC a DLP agent tags venv files with a named stream, and copy2 (CopyFile2 on Python 3.12) carries
    streams along, unseen in Explorer: the runtime is copied without them. A stand-in base install with planted
    streams, and the real packages of the venv."""
    spec = importlib.util.spec_from_file_location("bundle_check", ROOT / "scripts" / "bundle_check.py")
    bundle_check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bundle_check)
    base = tmp_path / "Python312"
    for rel in [*ROOT_FILES, "Lib/os.py", "Lib/email/__init__.py", "DLLs/_socket.pyd"]:
        (base / rel).parent.mkdir(parents=True, exist_ok=True)
        (base / rel).write_bytes(b"x")
    for rel in ("python.exe", "Lib/os.py", "Lib/email/__init__.py", "DLLs/_socket.pyd", "Lib/email"):
        with open(f"{base / rel}:sec.endpointdlp", "wb") as fh:
            fh.write(b"<dlp>sensitive information types</dlp>")
    out = tmp_path / "b" / "runtime"
    try:
        build_runtime.build_runtime(out, base=base)
        assert (out / "Lib" / "email" / "__init__.py").read_bytes() == b"x"
        assert [p for p in [out, *out.rglob("*")] if bundle_check.named_streams(p)] == []
        assert bundle_check.named_streams(base / "python.exe") == ["sec.endpointdlp"]      # the source keeps its own
    finally:
        remove_tree(tmp_path / "b")


def test_a_build_that_fails_part_way_leaves_no_folder(tmp_path, monkeypatch):
    base = tmp_path / "Python312"                           # a tiny stand-in for the base install
    for rel in [*ROOT_FILES, "Lib/os.py", "DLLs/_socket.pyd"]:
        (base / rel).parent.mkdir(parents=True, exist_ok=True)
        (base / rel).write_bytes(b"x")

    def copy_fails(dist, site):
        raise PermissionError(f"{site} is not writable")

    monkeypatch.setattr(build_runtime, "_copy_by_record", copy_fails)
    out = tmp_path / "out" / "runtime"
    with pytest.raises(PermissionError):
        build_runtime.build_runtime(out, base=base)
    assert not out.exists() and (base / "Lib" / "os.py").read_bytes() == b"x"


# ---------------------------------------------------------------------------
# a built runtime
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """One runtime for the build tests, at <temp>\\b\\runtime (b stands for the app folder), with its file list
    taken before any test runs its python.exe. The folder is deleted when the module's tests are done."""
    app_folder = tmp_path_factory.mktemp("runtime_build") / "b"
    out = app_folder / "runtime"
    try:
        result = build_runtime.build_runtime(out)
        files = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())
        size = sum((out / f).stat().st_size for f in files)
        yield SimpleNamespace(out=out, result=result, files=files, bytes=size)
    finally:
        remove_tree(app_folder)


def test_a_built_runtime_is_isolated_and_has_fts5(built):     # the build: a few seconds and about 40 MB in temp
    # CHECK prints "isolated=<sys.flags.isolated>", "fts5=ok" after creating an fts5 table, and "daybook=found|missing"
    out = run([built.out / "python.exe", "-c", CHECK], env=dict(os.environ, PYTHONPATH=str(ROOT)))
    assert out.stdout.split() == ["isolated=1", "fts5=ok", "daybook=missing"], out.stderr   # PYTHONPATH ignored


def test_a_built_runtime_ignores_the_users_own_packages(built, tmp_path):
    # pip install --user puts packages in %APPDATA%\Python\Python312\site-packages; site would add that folder
    # ahead of the runtime's own packages, run its .pth files and import usercustomize
    user_site = tmp_path / "AppData" / "Python" / "Python312" / "site-packages"
    user_site.mkdir(parents=True)
    (user_site / "fastapi.py").write_text("print('user fastapi')\n", encoding="utf-8")
    (user_site / "usercustomize.py").write_text("print('usercustomize ran')\n", encoding="utf-8")
    (user_site / "planted.pth").write_text("import sys; print('pth ran')\n", encoding="utf-8")
    env = dict(os.environ, APPDATA=str(tmp_path / "AppData"), PYTHONUSERBASE=str(tmp_path / "AppData" / "Python"))
    done = run([built.out / "python.exe", "-B", "-c", WHERE], env=env)
    lines = done.stdout.splitlines()
    assert [line.split("=", 1)[0] for line in lines] == ["fastapi", "path"], done.stdout + done.stderr  # nothing ran
    assert Path(lines[0].split("=", 1)[1]).is_relative_to(built.out / "Lib" / "site-packages")
    assert str(user_site) not in lines[1]


def test_a_built_runtime_holds_the_trimmed_python_and_the_locked_packages(built):
    files = built.files
    assert built.result == {"files": len(files), "bytes": built.bytes}
    assert {f.split("/")[0] for f in files} == ROOT_FILES | {"Lib", "DLLs", "python312._pth"}
    pth = (built.out / "python312._pth").read_text(encoding="ascii").splitlines()
    assert pth == ["Lib", "DLLs", "..", "Lib\\site-packages"]                 # no "import site": see the test above
    assert not [f for f in files if "__pycache__" in f.split("/") or f.endswith(".pyc")]

    lib = {f.split("/")[1] for f in files if f.startswith("Lib/")}
    assert {"os.py", "site.py", "asyncio", "sqlite3", "site-packages"} <= lib and not lib & LEFT_OUT_OF_LIB
    dlls = {f.split("/")[1].lower() for f in files if f.startswith("DLLs/")}
    assert {"_sqlite3.pyd", "sqlite3.dll", "_ctypes.pyd", "_socket.pyd", "_ssl.pyd"} <= dlls
    assert not [d for d in dlls if d.startswith(("_test", "_ctypes_test", "_tkinter", "tcl", "tk"))]

    # site-packages: every file of each locked distribution's RECORD, except __pycache__, console scripts and a
    # .agents folder inside a package (the next test)
    site = {PurePosixPath(f).relative_to("Lib/site-packages") for f in files if f.startswith("Lib/site-packages/")}
    closure = build_runtime.runtime_closure(ROOT / "requirements.txt")
    expected = {PurePosixPath(entry) for dist in closure.values() for entry in dist.files
                if "__pycache__" not in entry.parts and ".." not in entry.parts and entry.suffix != ".pyc"
                and ".agents" not in entry.parts[1:-1]}
    assert site == expected
    infos = {p.parts[0][:-len(".dist-info")] for p in site if p.parts[0].endswith(".dist-info")}
    assert {canonicalize_name(info.split("-", 1)[0]): info.split("-", 1)[1] for info in infos} == locked()
    for name, dist in closure.items():                           # and its license files, as its metadata names them
        info = next(entry.parts[0] for entry in dist.files if entry.parts[0].endswith(".dist-info"))
        licenses = {PurePosixPath(value).name for value in dist.metadata.get_all("License-File") or []}
        assert licenses and licenses <= {p.name for p in site if p.parts[0] == info}, name


def test_a_built_runtime_leaves_out_notes_for_coding_agents(built):
    """fastapi 0.162.0's RECORD lists 7 Markdown files for coding agents in fastapi/.agents (SKILL.md and its
    references), which no module imports: a .agents folder inside a package stays out of the runtime. The test above
    checks that every other file of the RECORD is there."""
    closure = build_runtime.runtime_closure(ROOT / "requirements.txt")
    notes = {PurePosixPath(entry) for dist in closure.values() for entry in dist.files if ".agents" in entry.parts}
    assert len(notes) == 7 and {entry.parts[:2] for entry in notes} == {("fastapi", ".agents")}
    assert [f for f in built.files if ".agents" in f.split("/")] == []


def test_a_built_runtime_imports_every_app_module(built):
    modules = ["daybook." + p.stem for p in sorted((ROOT / "daybook").glob("*.py")) if p.stem != "__init__"]
    modules += ["fastapi", "uvicorn", "openpyxl", "pydantic_core", "sqlite3"]
    done = run([built.out / "python.exe", "-B", "-c", IMPORT_ALL, ROOT, *modules])
    assert (done.returncode, done.stdout.split()) == (0, ["imported", str(len(modules))]), done.stderr
