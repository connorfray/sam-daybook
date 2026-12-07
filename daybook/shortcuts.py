"""Windows shortcuts: the desktop shortcut and Start at login (SPEC section 15, step 6).

Shortcuts are written by PowerShell through WScript.Shell, which needs no admin
rights. Every app shortcut runs pythonw_path() -m daybook (plus --profile acceptance
for that profile) in the app folder, with the teal icon web\\icons\\daybook.ico:
<app>\\runtime\\pythonw.exe when the copy carries its own Python (USB and installed
copies), else <app>\\.venv\\Scripts\\pythonw.exe (a developer copy), the same choice
Start SAM Daybook.cmd makes. Values reach PowerShell as environment variables, so
paths with spaces or quotes need no escaping.

Two copies on one PC (a developer's and the one Set up installs) share the shortcut
names. A shortcut that starts another copy, or cannot be read, is never repointed or
deleted: this copy's goes beside it as "SAM Daybook (installed).lnk", the name Set up
gives its desktop icon in the same case (starts_this_copy, beside_name).

    python -m daybook.shortcuts --desktop [--profile acceptance]
    python -m daybook.shortcuts --start-at-login on|off [--profile acceptance]
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import subprocess
from pathlib import Path
from typing import Dict, List, Optional

from .config import APP_DIR, WEB_DIR
from .places import desktop_folder, startup_folder     # the shell folders live in places

log = logging.getLogger("daybook.shortcuts")

APP_NAME = "SAM Daybook"
ICON = WEB_DIR / "icons" / "daybook.ico"
LAUNCH_PROFILES = ("real", "acceptance")       # profiles a shortcut can start
POWERSHELL_TIMEOUT_S = 60

_CREATE_PS = "; ".join([
    "$ErrorActionPreference = 'Stop'",
    "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:DAYBOOK_LNK)",
    "$s.TargetPath = [string]$env:DAYBOOK_TARGET",
    "$s.Arguments = [string]$env:DAYBOOK_ARGS",
    "$s.WorkingDirectory = [string]$env:DAYBOOK_WORKDIR",
    "$s.IconLocation = [string]$env:DAYBOOK_ICON",
    "$s.Description = [string]$env:DAYBOOK_DESC",
    "$s.WindowStyle = 1",
    "$s.Save()",
])

_READ_PS = "; ".join([
    "$ErrorActionPreference = 'Stop'",
    "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8",
    "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:DAYBOOK_LNK)",
    "[ordered]@{TargetPath = $s.TargetPath; Arguments = $s.Arguments; WorkingDirectory = $s.WorkingDirectory; "
    "IconLocation = $s.IconLocation; Description = $s.Description} | ConvertTo-Json -Compress",
])


def run_powershell(script: str, values: Dict[str, str]) -> str:
    """Run a PowerShell command with values passed as environment variables; returns stdout."""
    env = dict(os.environ)
    env.update(values)
    done = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        env=env, capture_output=True, timeout=POWERSHELL_TIMEOUT_S,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if done.returncode != 0:
        detail = done.stderr.decode("utf-8", "replace").strip()
        raise OSError(f"PowerShell failed with exit code {done.returncode}: {detail[:500]}")
    return done.stdout.decode("utf-8", "replace")


def pythonw_path(app_dir: Path = APP_DIR) -> Path:
    """The pythonw.exe that starts the copy in app_dir: runtime\\pythonw.exe when the copy carries its own Python
    (a USB or installed copy), else .venv\\Scripts\\pythonw.exe (a developer copy), even when that is missing too."""
    runtime = Path(app_dir) / "runtime" / "pythonw.exe"
    return runtime if runtime.is_file() else Path(app_dir) / ".venv" / "Scripts" / "pythonw.exe"


def shortcut_name(profile_name: str = "real") -> str:
    return f"{APP_NAME}.lnk" if profile_name == "real" else f"{APP_NAME} ({profile_name}).lnk"


def launch_args(profile_name: str = "real") -> str:
    return "-m daybook" if profile_name == "real" else f"-m daybook --profile {profile_name}"


def desktop_shortcut_path(profile_name: str = "real") -> Path:
    return desktop_folder() / shortcut_name(profile_name)


def startup_shortcut_path(profile_name: str = "real") -> Path:
    return startup_folder() / shortcut_name(profile_name)


def create_shortcut(lnk_path, target, args: str, workdir, icon, description: str) -> Path:
    """Write a .lnk file (WScript.Shell). icon is an .ico path, optionally with ',index'."""
    lnk = Path(lnk_path)
    if lnk.suffix.lower() != ".lnk":
        raise ValueError(f"A shortcut path must end in .lnk: {lnk}")
    if not lnk.parent.is_dir():
        raise ValueError(f"Folder not found: {lnk.parent}")
    icon_text = str(icon)
    if not re.search(r",-?\d+$", icon_text):
        icon_text += ",0"
    run_powershell(_CREATE_PS, {
        "DAYBOOK_LNK": str(lnk),
        "DAYBOOK_TARGET": str(target),
        "DAYBOOK_ARGS": args or "",
        "DAYBOOK_WORKDIR": str(workdir),
        "DAYBOOK_ICON": icon_text,
        "DAYBOOK_DESC": description or "",
    })
    log.info("shortcut written: %s", lnk)
    return lnk


def read_shortcut(lnk_path) -> Dict[str, str]:
    """TargetPath, Arguments, WorkingDirectory, IconLocation, and Description of a .lnk file."""
    lnk = Path(lnk_path)
    if not lnk.is_file():
        raise FileNotFoundError(str(lnk))
    return json.loads(run_powershell(_READ_PS, {"DAYBOOK_LNK": str(lnk)}).strip())


def create_app_shortcut(lnk_path, profile_name: str = "real") -> Path:
    """A shortcut that starts this copy of SAM Daybook (APP_DIR) for profile_name with its pythonw (no console
    window)."""
    if profile_name not in LAUNCH_PROFILES:
        raise ValueError(f"Shortcuts can start the real or acceptance profile, not {profile_name!r}")
    description = APP_NAME if profile_name == "real" else f"{APP_NAME} ({profile_name} profile)"
    return create_shortcut(lnk_path, pythonw_path(APP_DIR), launch_args(profile_name), APP_DIR, ICON, description)


def _same_path(a, b) -> bool:
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


def starts_this_copy(lnk) -> bool:
    """True when the shortcut lnk starts this copy (APP_DIR): its working folder is APP_DIR and its target is this
    copy's runtime\\pythonw.exe or .venv\\Scripts\\pythonw.exe (pythonw_path picks one). A shortcut that cannot be
    read counts as another copy's, so it is kept."""
    try:
        info = read_shortcut(lnk)
    except Exception:
        log.info("could not read %s; it is kept as another copy's", lnk, exc_info=True)
        return False
    target, workdir = info.get("TargetPath") or "", info.get("WorkingDirectory") or ""
    pythons = (APP_DIR / "runtime" / "pythonw.exe", APP_DIR / ".venv" / "Scripts" / "pythonw.exe")
    return bool(target and workdir) and _same_path(workdir, APP_DIR) and any(_same_path(target, p) for p in pythons)


def beside_name(lnk: Path) -> Path:
    """Where this copy's shortcut goes when lnk starts another copy: "SAM Daybook (installed).lnk" beside it."""
    return lnk.with_name(f"{lnk.stem} (installed){lnk.suffix}")


def place_app_shortcut(lnk: Path, profile_name: str = "real") -> Path:
    """Write this copy's shortcut at lnk, or at beside_name(lnk) when lnk starts another copy, which is never
    repointed. Once lnk is free or this copy's again, the second name goes, so this copy has one shortcut there.
    OSError when both names start other copies (nothing is written then)."""
    lnk = Path(lnk)
    second = beside_name(lnk)
    if lnk.is_file() and not starts_this_copy(lnk):
        if second.is_file() and not starts_this_copy(second):
            raise OSError(f"{lnk.name} and {second.name} in {lnk.parent} start other copies of {APP_NAME}")
        log.info("%s starts another copy of %s; this copy's shortcut is %s", lnk, APP_NAME, second.name)
        return create_app_shortcut(second, profile_name)
    made = create_app_shortcut(lnk, profile_name)
    if second.is_file() and starts_this_copy(second):
        second.unlink()
        log.info("shortcut removed: %s (this copy has %s again)", second, lnk.name)
    return made


def create_desktop_shortcut(profile_name: str = "real") -> Path:
    return place_app_shortcut(desktop_shortcut_path(profile_name), profile_name)


def set_start_at_login(enabled: bool, profile_name: str = "real", *, folder=None) -> Optional[Path]:
    """Add or remove the profile's shortcut in the Startup folder (no admin rights needed).

    Profiles other than real and acceptance (tests, scratch runs) are skipped unless a
    folder is given, so a test can never touch the real Startup folder. On writes this
    copy's shortcut (place_app_shortcut: beside another copy's, never over it); off
    removes this copy's under either name and keeps another copy's. Returns the path of
    this copy's shortcut (the plain name when it has none), or None when skipped.
    """
    if folder is None and profile_name not in LAUNCH_PROFILES:
        log.info("start at login skipped for profile %s", profile_name)
        return None
    lnk = (Path(folder) if folder is not None else startup_folder()) / shortcut_name(profile_name)
    if enabled:
        return place_app_shortcut(lnk, profile_name)
    removed = None
    for path in (lnk, beside_name(lnk)):
        if not path.is_file():
            continue
        if starts_this_copy(path):
            path.unlink()
            log.info("shortcut removed: %s", path)
            removed = removed or path
        else:
            log.info("%s starts another copy of %s; it is kept", path, APP_NAME)
    return removed or lnk


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m daybook.shortcuts", description="Create SAM Daybook shortcuts.")
    parser.add_argument("--profile", choices=LAUNCH_PROFILES, default="real")
    parser.add_argument("--desktop", action="store_true", help="create the desktop icon")
    parser.add_argument("--start-at-login", choices=("on", "off"),
                        help="add or remove the Startup folder shortcut (the Settings page does the same)")
    args = parser.parse_args(argv)
    if not args.desktop and not args.start_at_login:
        parser.error("nothing to do: use --desktop or --start-at-login")
    if args.desktop:
        print(f"Desktop icon: {create_desktop_shortcut(args.profile)}")
    if args.start_at_login:
        path = set_start_at_login(args.start_at_login == "on", args.profile)
        print(f"Start at login {args.start_at_login}: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
