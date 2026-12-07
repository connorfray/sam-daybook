r"""Build the portable Python folder that travels beside the app (a copy of this PC's Python).

    PY scripts\build_runtime.py --out <new folder>

PY is the app's .venv Python with -B, which also has the packaging library this script reads requirements with.
The runtime is a copy of the Python that the venv was made from (sys.base_prefix; the base folder is never typed),
trimmed to what the app needs, plus the runtime packages installed in the venv:

    python.exe, pythonw.exe, python3.dll, python312.dll, vcruntime140.dll, vcruntime140_1.dll, LICENSE.txt
    Lib\                the standard library without its tests, tkinter, IDLE, turtle, ensurepip, venv, lib2to3,
                        pydoc_data, unittest and __pycache__
    DLLs\               the extension modules without the test modules, _tkinter and Tcl/Tk
    Lib\site-packages\  the runtime closure of requirements.txt, which must match requirements.lock: every file in
                        each package's RECORD, its license files included, without __pycache__, without a .agents
                        folder inside a package (fastapi's notes for coding agents, Markdown that no module
                        imports) and without the console scripts that pip put in the venv's Scripts folder
    python312._pth      Lib, DLLs, .. and Lib\site-packages. With this file Python runs in isolated mode: it
                        ignores PYTHONPATH, PYTHONHOME and the registry and finds modules only in those folders,
                        .. being the app folder above the runtime. It does not import site, so the user's own
                        packages (pip install --user) never mix in

It reads the base install and the venv, writes only into --out, which must not exist yet and must not be inside the
base install, the venv, this app folder or any other copy of SAM Daybook (a folder that holds daybook\__init__.py,
like the copy in use beside a worktree: a runtime folder there would become the Python that the app's .cmd and
shortcuts start, so a drive folder gets its runtime before its code), and downloads nothing. Each file is copied
with its data, times and read-only mark only (copy_plain), never with the named streams a copy2 would carry along.
When the venv's runtime packages differ from requirements.lock, it stops before it writes anything. It prints the
number of files and their size; exit 0, or 2 with the reason when it refused.
"""
from __future__ import annotations

import argparse
import importlib.metadata as md
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parent.parent
REQUIREMENTS = ROOT / "requirements.txt"
LOCK = ROOT / "requirements.lock"

ROOT_FILES = ("python.exe", "pythonw.exe", "python3.dll", "python312.dll", "vcruntime140.dll", "vcruntime140_1.dll",
              "LICENSE.txt")
# Left out of Lib at any depth, as in the reviewed prototype (turtle.py needs tkinter; idle_test is in idlelib)
LIB_SKIP = frozenset({"site-packages", "test", "tkinter", "idlelib", "turtledemo", "ensurepip", "venv", "lib2to3",
                      "pydoc_data", "unittest", "__pycache__", "turtle.py", "idle_test"})
# Left out of DLLs, as in the reviewed prototype: test modules, Tk, the file icons and the signing catalog
DLL_SKIP = re.compile(r"(_test.*|_ctypes_test\.pyd|_tkinter\.pyd|tcl86t\.dll|tk86t\.dll|py.*\.ico|python_lib\.cat)",
                      re.IGNORECASE)
# Left out of site-packages: a .agents folder inside a package, notes for coding agents that no module imports
# (fastapi 0.162.0 has SKILL.md and references\*.md in fastapi\.agents\skills\fastapi)
AGENT_NOTES = ".agents"
PTH_NAME = "python312._pth"
# Lib\site-packages by name, not "import site": site would also add the user's own site-packages folder
# (%APPDATA%\Python\Python312\site-packages, where pip install --user goes) ahead of the runtime's packages, run
# the .pth files there and import usercustomize, and the runtime would no longer be only the locked packages.
PTH_LINES = ("Lib", "DLLs", "..", r"Lib\site-packages")

# Requirement markers are evaluated for the runtime: CPython 3.12 on 64-bit Windows.
MARKER_ENV = {
    "implementation_name": "cpython",
    "implementation_version": "3.12.10",
    "os_name": "nt",
    "platform_machine": "AMD64",
    "platform_python_implementation": "CPython",
    "platform_system": "Windows",
    "python_full_version": "3.12.10",
    "python_version": "3.12",
    "sys_platform": "win32",
}
COMMENT = re.compile(r"(^|\s)#.*$")
LOCK_LINE = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s=]+)")


def _lines(path: Path) -> List[Tuple[int, str]]:
    """(line number, text) for each line of a requirements or lock file that is not blank once its comment is gone."""
    found: List[Tuple[int, str]] = []
    for number, raw in enumerate(Path(path).read_text(encoding="utf-8-sig").splitlines(), start=1):
        text = COMMENT.sub("", raw).strip()
        if text:
            found.append((number, text))
    return found


def _applies(req: Requirement, extra: str) -> bool:
    return req.marker is None or req.marker.evaluate(dict(MARKER_ENV, extra=extra))


def runtime_closure(requirements: Path) -> Dict[str, md.Distribution]:
    """The distributions the app needs at run time, found in this Python's environment (the dev venv) and keyed by
    normalized name: the requirements in the file, then the requirements of each, and so on.

    Markers are evaluated for the runtime (MARKER_ENV). Extras named in a requirement, like uvicorn[standard], bring
    in the requirements under those extras too. A requirement that is not installed raises
    importlib.metadata.PackageNotFoundError.
    """
    closure: Dict[str, md.Distribution] = {}
    extras_done: Dict[str, Set[str]] = {}
    todo = [req for req in (Requirement(text) for _, text in _lines(requirements)) if _applies(req, "")]
    while todo:
        req = todo.pop()
        key = canonicalize_name(req.name)
        done = extras_done.setdefault(key, set())
        new = ({""} | {canonicalize_name(extra) for extra in req.extras}) - done
        if not new:
            continue
        done |= new
        if key not in closure:
            closure[key] = md.distribution(req.name)
        for text in closure[key].requires or []:
            dep = Requirement(text)
            if any(_applies(dep, extra) for extra in new):
                todo.append(dep)
    return dict(sorted(closure.items()))


def lock_problems(closure: Dict[str, md.Distribution], lock: Path) -> List[str]:
    """One line per difference between the closure (what this Python has installed) and the lock file; [] when they
    match. A difference is a line that is not name==version, a package pinned twice, a package the closure needs and
    the lock does not pin, another version, or a package the lock pins and the closure does not need."""
    lock = Path(lock)
    pinned: Dict[str, str] = {}
    problems: List[str] = []
    for number, line in _lines(lock):
        match = LOCK_LINE.fullmatch(line)
        if match is None:
            problems.append(f"{lock.name} line {number} is not name==version: {line}")
            continue
        key = canonicalize_name(match.group(1))
        if key in pinned:
            problems.append(f"{lock.name} line {number} pins {key} a second time")
            continue
        pinned[key] = match.group(2)
    needed = {canonicalize_name(name): dist.version for name, dist in closure.items()}
    for key, version in sorted(needed.items()):
        if key not in pinned:
            problems.append(f"{key}=={version} is needed at run time but is not in {lock.name}")
        elif pinned[key] != version:
            problems.append(f"{key}: {lock.name} pins {pinned[key]}, but {version} is installed")
    for key in sorted(set(pinned) - set(needed)):
        problems.append(f"{key}=={pinned[key]} is in {lock.name} but is not needed at run time")
    return problems


def _skip_in_lib(folder: str, names: List[str]) -> List[str]:
    return [name for name in names if name in LIB_SKIP or name.endswith(".pyc")]


def copy_plain(src, dst) -> str:
    """Copy a file's data, then its times and read-only mark, and nothing else. shutil.copy2 on Python 3.12 calls
    CopyFile2, which also carries the file's named streams, unseen in Explorer: on this PC a DLP agent tags venv
    files with one, and it would travel to the drive. Returns dst, as copy2 does, for shutil.copytree."""
    shutil.copyfile(src, dst)
    shutil.copystat(src, dst)
    return dst


def _copy_by_record(dist: md.Distribution, site: Path) -> None:
    """Copy every file in the distribution's RECORD to the same place under site: the package and its .dist-info
    folder with the license files. Left out: __pycache__ and .pyc files, a .agents folder inside a package
    (AGENT_NOTES), and entries outside site-packages (the console scripts in the venv's Scripts folder)."""
    entries = dist.files
    if not entries:
        raise RuntimeError(f"{dist.metadata['Name']} has no RECORD file, so its files are not known.")
    for entry in entries:
        if "__pycache__" in entry.parts or entry.suffix == ".pyc":
            continue
        if AGENT_NOTES in entry.parts[1:-1]:        # a folder inside the package (parts[0]), not a file of that name
            continue
        target = site.joinpath(*entry.parts)
        if ".." in entry.parts or site not in target.parents:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        copy_plain(entry.locate(), target)


def _inside(path: Path, folder: Path) -> bool:
    """path is folder or inside it, links (junctions too) followed as far as they exist."""
    a, b = os.path.normcase(os.path.realpath(path)), os.path.normcase(os.path.realpath(folder))
    return a == b or a.startswith(b.rstrip("\\/") + os.sep)


def _copy_of_sam_daybook(path: Path) -> Optional[Path]:
    """The folder that holds daybook\\__init__.py (a copy of SAM Daybook) among path and the folders above it, links
    (junctions too) followed as far as they exist; None when there is none."""
    real = Path(os.path.realpath(path))
    for folder in (real, *real.parents):
        if (folder / "daybook" / "__init__.py").is_file():
            return folder
    return None


def build_runtime(out: Path, base: Path = Path(sys.base_prefix), venv: Path = Path(sys.prefix)) -> Dict[str, int]:
    """Make the runtime folder out (see the module docstring) from the Python in base and the runtime packages in
    this Python's environment (venv). Returns {"files", "bytes"}: what out holds.

    Refuses, before it writes anything, an out inside base, venv, this app folder or another copy of SAM Daybook
    (RuntimeError), an out that exists (FileExistsError), and a venv whose runtime packages differ from
    requirements.lock (RuntimeError, one line per difference). When a step fails part way, the folder it made is
    removed, so no half-built runtime is left behind.
    """
    out, base, venv = Path(out), Path(base), Path(venv)
    for folder, what in ((base, "the Python it copies"), (venv, "the venv its packages come from"),
                         (ROOT, "this app's folder")):
        if _inside(out, folder):
            raise RuntimeError(f"--out {out} is inside {folder}, {what}. Pick a folder outside it.")
    app = _copy_of_sam_daybook(out)
    if app is not None:
        raise RuntimeError(f"--out {out} is inside {app}, another copy of SAM Daybook. Pick a folder outside it.")
    if out.exists():
        raise FileExistsError(f"{out} already exists. Delete it, or pick another --out.")
    closure = runtime_closure(REQUIREMENTS)
    problems = lock_problems(closure, LOCK)
    if problems:
        raise RuntimeError(f"The runtime packages in this Python do not match {LOCK.name}:\n" + "\n".join(problems))
    out.mkdir(parents=True)                 # without exist_ok: a folder made since the check is refused as well
    try:
        for name in ROOT_FILES:
            copy_plain(base / name, out / name)
        shutil.copytree(base / "Lib", out / "Lib", ignore=_skip_in_lib, copy_function=copy_plain)
        (out / "DLLs").mkdir()
        for path in sorted((base / "DLLs").iterdir()):
            if path.is_file() and not DLL_SKIP.fullmatch(path.name):
                copy_plain(path, out / "DLLs" / path.name)
        site = out / "Lib" / "site-packages"
        site.mkdir()
        for dist in closure.values():
            _copy_by_record(dist, site)
        (out / PTH_NAME).write_text("\n".join(PTH_LINES) + "\n", encoding="ascii", newline="\r\n")
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise
    files = [path for path in out.rglob("*") if path.is_file()]
    return {"files": len(files), "bytes": sum(path.stat().st_size for path in files)}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build the portable Python folder that travels beside SAM Daybook.")
    parser.add_argument("--out", required=True, type=Path, help="the runtime folder to make; it must not exist yet")
    args = parser.parse_args(argv)
    try:
        result = build_runtime(args.out)
    except (FileExistsError, RuntimeError, md.PackageNotFoundError) as exc:
        print(exc)
        return 2
    print(f"{result['files']:,} files, {result['bytes'] / 1e6:.1f} MB in {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
