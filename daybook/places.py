"""Folders Windows knows, and where live data may go (USB or .zip sharing).

A new install keeps its database and logs in %LOCALAPPDATA%\\SAM Daybook, on the PC. An app folder that
already has a data folder (a copy from before installs) keeps using it. Live data is never kept inside
OneDrive (a SharePoint library that OneDrive syncs counts too), on a network drive or on a removable drive:
storage_problem() names the reason from the path text, the folders OneDrive syncs and the drive type alone, and
never opens the path, so a missing server or drive cannot stall the launcher.

Standard library only. ctypes and winreg are imported inside the functions that call Windows, so importing
this module adds nothing to the launcher's fast path.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import List, Optional, Tuple

APP_FOLDER = "SAM Daybook"

CSIDL_PROGRAMS = 0x0002                 # the Start menu's Programs folder
CSIDL_PERSONAL = 0x0005                 # Documents
CSIDL_STARTUP = 0x0007
CSIDL_DESKTOPDIRECTORY = 0x0010

ONEDRIVE_VARIABLES = ("OneDrive", "OneDriveCommercial", "OneDriveConsumer")
# Where Windows lists the folders OneDrive syncs for the user (HKCU, read only). A SharePoint library synced to
# <home>\<organization>\<site> - Documents is in both lists, but under no OneDrive* variable.
ONEDRIVE_ACCOUNTS_KEY = "Software\\Microsoft\\OneDrive\\Accounts"     # <account>\Tenants\<tenant>: value names
ONEDRIVE_MOUNTS_KEY = "Software\\SyncEngines\\Providers\\OneDrive"    # <library>: MountPoint

# GetDriveTypeW answers; 0 (unknown) and 1 (no such drive) are both "unknown"
DRIVE_TYPES = {2: "removable", 3: "fixed", 4: "remote", 5: "cdrom", 6: "ramdisk"}

INSIDE_ONEDRIVE = "inside OneDrive"
ON_A_NETWORK_DRIVE = "on a network drive"
ON_A_REMOVABLE_DRIVE = "on a removable drive"

_DEVICE_PREFIXES = ("\\\\?\\", "\\\\.\\")


def _full_path(value) -> Optional[str]:
    """value, stripped, when it is text holding a full path (C:\\... or \\\\server\\share), else None.

    A blank or relative value names no folder: read as a path it would mean the current folder.
    """
    text = value.strip() if isinstance(value, str) else ""
    return text if os.path.splitdrive(text)[0] and os.path.isabs(text) else None


def _env_path(name: str) -> Optional[str]:
    """The environment variable's value when it is a full path, else None (see _full_path)."""
    return _full_path(os.environ.get(name, ""))


def local_app_data() -> Path:
    """%LOCALAPPDATA%, read on every call (tests point it at a temp folder), else <home>\\AppData\\Local."""
    value = _env_path("LOCALAPPDATA")
    return Path(value) if value else Path.home() / "AppData" / "Local"


def _shell_folder(csidl: int, fallback: Path) -> Path:
    """A shell folder that follows redirection (the Desktop and Documents may live in OneDrive)."""
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(1024)
        if ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buf) == 0 and buf.value:
            return Path(buf.value)
    except Exception:
        pass
    return fallback


def _start_menu_programs() -> Path:
    roaming = _env_path("APPDATA")
    base = Path(roaming) if roaming else Path.home() / "AppData" / "Roaming"
    return base / "Microsoft" / "Windows" / "Start Menu" / "Programs"


def documents_folder() -> Path:
    return _shell_folder(CSIDL_PERSONAL, Path.home() / "Documents")


def desktop_folder() -> Path:
    return _shell_folder(CSIDL_DESKTOPDIRECTORY, Path.home() / "Desktop")


def startup_folder() -> Path:
    return _shell_folder(CSIDL_STARTUP, _start_menu_programs() / "Startup")


def programs_folder() -> Path:
    """The Start menu's Programs folder (for a Start menu shortcut), not %LOCALAPPDATA%\\Programs."""
    return _shell_folder(CSIDL_PROGRAMS, _start_menu_programs())


def _plain(path) -> str:
    """The path as full Windows text, with a \\\\?\\ or \\\\.\\ prefix taken off a drive letter or a UNC
    share (\\\\?\\UNC\\server\\share becomes \\\\server\\share). Text only: nothing is opened."""
    text = os.path.abspath(os.fspath(path))
    if text.startswith(_DEVICE_PREFIXES):
        rest = text[4:]
        if rest[:4].upper() == "UNC\\":
            return "\\\\" + rest[4:]
        if rest[1:2] == ":":
            return rest
    return text


def _key(path) -> str:
    return os.path.normcase(_plain(path))


def onedrive_roots() -> List[Path]:
    """The folders named by OneDrive, OneDriveCommercial and OneDriveConsumer when set, each folder once."""
    roots: List[Path] = []
    seen = set()
    for name in ONEDRIVE_VARIABLES:
        value = _env_path(name)
        if value and _key(value) not in seen:
            seen.add(_key(value))
            roots.append(Path(value))
    return roots


def _registry_sync_roots() -> List[Path]:
    """The folders OneDrive syncs for this user, as Windows lists them: the value names under each
    ONEDRIVE_ACCOUNTS_KEY\\<account>\\Tenants\\<tenant>, then the MountPoint of each library under
    ONEDRIVE_MOUNTS_KEY. Each folder once, full paths only. Read only; [] when there is no OneDrive or the
    registry cannot be read, so this never fails the launcher.
    """
    try:
        import winreg

        def subkeys(path: str) -> List[str]:
            names: List[str] = []
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
                    while True:
                        names.append(winreg.EnumKey(key, len(names)))
            except OSError:                 # no such key, or no more subkeys
                return names

        def value_names(path: str) -> List[str]:
            names: List[str] = []
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
                    while True:
                        names.append(winreg.EnumValue(key, len(names))[0])
            except OSError:
                return names

        def mount_point(path: str):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
                    return winreg.QueryValueEx(key, "MountPoint")[0]
            except OSError:
                return None

        found: list = []
        for account in subkeys(ONEDRIVE_ACCOUNTS_KEY):
            tenants = ONEDRIVE_ACCOUNTS_KEY + "\\" + account + "\\Tenants"
            for tenant in subkeys(tenants):
                found += value_names(tenants + "\\" + tenant)
        for library in subkeys(ONEDRIVE_MOUNTS_KEY):
            found.append(mount_point(ONEDRIVE_MOUNTS_KEY + "\\" + library))
    except Exception:
        return []
    roots: List[Path] = []
    seen = set()
    for value in found:
        text = _full_path(value)
        if text and _key(text) not in seen:
            seen.add(_key(text))
            roots.append(Path(text))
    return roots


def sync_roots() -> List[Path]:
    """Every folder OneDrive syncs: onedrive_roots() first, then those Windows lists (_registry_sync_roots),
    such as SharePoint libraries. Each folder once."""
    roots = onedrive_roots()
    seen = {_key(root) for root in roots}
    for root in _registry_sync_roots():
        if _key(root) not in seen:
            seen.add(_key(root))
            roots.append(root)
    return roots


def drive_type(path) -> str:
    """The type of the drive that holds path: fixed, removable, remote, cdrom, ramdisk or unknown.

    A UNC path (\\\\server\\share) is "remote" from its text alone: no server is asked, so a missing one
    never stalls the launcher or a test. For a drive letter Windows reports the type (GetDriveTypeW),
    which opens nothing on the drive.
    """
    text = _plain(path)
    if text.startswith(_DEVICE_PREFIXES):
        return "unknown"                # a volume or device path: no drive letter to ask about
    if text.startswith("\\\\"):
        return "remote"
    drive = os.path.splitdrive(text)[0]
    if len(drive) != 2 or drive[1] != ":":
        return "unknown"
    try:
        import ctypes
        kind = ctypes.windll.kernel32.GetDriveTypeW(drive + "\\")
    except Exception:
        return "unknown"
    return DRIVE_TYPES.get(kind, "unknown")


def storage_problem(path) -> Optional[str]:
    """Why live data must not be kept in path: "inside OneDrive" (a SharePoint library OneDrive syncs too),
    "on a network drive", "on a removable drive", or None. Decided from the path text, sync_roots() and
    drive_type(); the path itself is never opened."""
    where = _key(path)
    for root in sync_roots():
        top = _key(root)
        if where == top or where.startswith(top.rstrip("\\") + "\\"):
            return INSIDE_ONEDRIVE
    kind = drive_type(path)
    if kind == "remote":
        return ON_A_NETWORK_DRIVE
    if kind in ("removable", "cdrom"):
        return ON_A_REMOVABLE_DRIVE
    return None


def data_dirs(app_dir) -> Tuple[Path, Path]:
    """(data folder, logs folder) for the app in app_dir.

    When app_dir has a data folder (a copy from before installs), both stay beside the code, even while
    its daybook.db is missing or being restored, so that copy never switches to a blank database in
    AppData. Otherwise both go in %LOCALAPPDATA%\\SAM Daybook. A bundle never has a data folder.
    """
    app = Path(app_dir)
    if (app / "data").is_dir():
        return app / "data", app / "logs"
    base = local_app_data() / APP_FOLDER
    return base / "data", base / "logs"
