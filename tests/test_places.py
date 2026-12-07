"""daybook.places: the folders Windows knows, and where live data may go.

Nothing here opens a network path or makes a folder outside tmp_path: conftest points LOCALAPPDATA at
tmp_path / "LocalAppData", and a UNC path is judged from its text alone.
"""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

from daybook import config, places, shortcuts

ROOT = Path(__file__).resolve().parent.parent


def load_config_copy():
    """daybook/config.py run again as a module of its own, the way scripts/pin_settings.py reads an app
    folder's defaults. Its real_profile() is a fresh function, not the one conftest blocks; the test that
    uses it points its APP_DIR at tmp_path first."""
    name = "config_copy_for_test_places"
    spec = importlib.util.spec_from_file_location(name, ROOT / "daybook" / "config.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module                  # a dataclass looks its module up while it is made
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return module


# ---------------------------------------------------------------------------
# data folders
# ---------------------------------------------------------------------------

def test_data_dirs_keeps_a_legacy_database(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "daybook.db").touch()
    assert places.data_dirs(tmp_path) == (tmp_path / "data", tmp_path / "logs")


def test_data_dirs_defaults_to_local_app_data(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "lad"))
    assert places.data_dirs(tmp_path / "app") == (tmp_path / "lad" / "SAM Daybook" / "data",
                                                  tmp_path / "lad" / "SAM Daybook" / "logs")
    assert not (tmp_path / "lad").exists()      # it names the folders; the app makes them when it starts


def test_a_legacy_folder_stays_legacy_while_its_database_is_missing(tmp_path):
    (tmp_path / "data").mkdir()
    assert places.data_dirs(tmp_path) == (tmp_path / "data", tmp_path / "logs")


def test_tests_keep_local_app_data_in_a_temp_folder(tmp_path):
    # conftest's guard: a new install's folders, and those of every child process a test starts, stay in tmp
    assert os.environ["LOCALAPPDATA"] == str(tmp_path / "LocalAppData")
    assert places.local_app_data() == tmp_path / "LocalAppData"


def test_real_profile_takes_its_folders_from_data_dirs(tmp_path):
    loaded = load_config_copy()                 # also proves config.py still loads on its own by path
    loaded.APP_DIR = tmp_path / "app"           # never the real folder
    fresh = loaded.real_profile()
    assert (fresh.root, fresh.data_dir, fresh.logs_dir) == (tmp_path / "app",
                                                            tmp_path / "LocalAppData" / "SAM Daybook" / "data",
                                                            tmp_path / "LocalAppData" / "SAM Daybook" / "logs")
    (tmp_path / "app" / "data").mkdir(parents=True)
    legacy = loaded.real_profile()
    assert (legacy.data_dir, legacy.logs_dir) == (tmp_path / "app" / "data", tmp_path / "app" / "logs")
    assert not (tmp_path / "LocalAppData").exists()


# ---------------------------------------------------------------------------
# where live data may not go
# ---------------------------------------------------------------------------

def test_storage_problem_names_onedrive_network_and_removable(tmp_path, monkeypatch):
    monkeypatch.setenv("OneDriveCommercial", str(tmp_path / "od"))
    assert places.storage_problem(tmp_path / "od" / "x") == "inside OneDrive"
    assert places.storage_problem(r"\\server\share\x") == "on a network drive"
    monkeypatch.setattr(places, "drive_type", lambda p: "removable")
    assert places.storage_problem(tmp_path / "y") == "on a removable drive"


def test_storage_problem_is_none_on_a_fixed_disk(tmp_path):
    assert places.storage_problem(tmp_path) is None


def test_onedrive_roots_are_full_paths_named_once(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)                 # a blank or relative value read as a path would name this folder
    monkeypatch.setenv("OneDrive", str(tmp_path / "od"))
    monkeypatch.setenv("OneDriveCommercial", str(tmp_path / "OD"))     # Windows often sets both to one folder
    monkeypatch.setenv("OneDriveConsumer", "")
    assert places.onedrive_roots() == [tmp_path / "od"]
    monkeypatch.setenv("OneDrive", "OneDrive - Example Org")
    monkeypatch.setenv("OneDriveCommercial", "")
    assert places.onedrive_roots() == []
    assert places.storage_problem(tmp_path / "data") is None
    assert places.storage_problem(tmp_path / "OneDrive - Example Org" / "data") is None


def test_storage_problem_catches_a_sharepoint_library_that_onedrive_syncs(tmp_path, monkeypatch):
    # OneDrive syncs a SharePoint library to <home>\<organization>\<site> - Documents, outside every OneDrive*
    # variable; Windows lists it as a sync root (faked here, so the test never depends on this PC's registry)
    for name in places.ONEDRIVE_VARIABLES:
        monkeypatch.delenv(name, raising=False)
    library = tmp_path / "Example Org" / "Finance Team - Documents"
    monkeypatch.setattr(places, "_registry_sync_roots", lambda: [library])
    assert places.sync_roots() == [library]
    assert places.storage_problem(library / "SAM Daybook" / "data") == "inside OneDrive"
    assert places.storage_problem(str(library).upper()) == "inside OneDrive"
    assert places.storage_problem("\\\\?\\" + str(library / "data")) == "inside OneDrive"
    assert places.storage_problem(tmp_path / "Example Org" / "Finance Team - Documents 2") is None     # a sibling
    assert places.storage_problem(tmp_path / "Example Org") is None                                    # its parent
    monkeypatch.setenv("OneDriveCommercial", str(tmp_path / "od"))
    assert places.sync_roots() == [tmp_path / "od", library]          # the variables first, each folder once
    monkeypatch.setattr(places, "_registry_sync_roots", lambda: [library, tmp_path / "OD"])
    assert places.sync_roots() == [tmp_path / "od", library]


class FakeKey:
    def __init__(self, subkeys=None, values=None):
        self.subkeys, self.values = dict(subkeys or {}), dict(values or {})

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeWinreg:
    """The few winreg calls _registry_sync_roots makes, over a tree of FakeKeys. Read only, like the real use."""
    HKEY_CURRENT_USER = "HKCU"
    REG_SZ, REG_DWORD = 1, 4

    def __init__(self, tree):
        self.tree = tree

    def OpenKey(self, key, sub_key):
        node = self.tree if key == self.HKEY_CURRENT_USER else key
        for part in sub_key.split("\\"):
            if part not in node.subkeys:
                raise FileNotFoundError(2, "The system cannot find the file specified")
            node = node.subkeys[part]
        return node

    def EnumKey(self, key, index):
        names = list(key.subkeys)
        if index >= len(names):
            raise OSError(259, "No more data is available")
        return names[index]

    def EnumValue(self, key, index):
        items = list(key.values.items())
        if index >= len(items):
            raise OSError(259, "No more data is available")
        name, (value, kind) = items[index]
        return name, value, kind

    def QueryValueEx(self, key, name):
        if name not in key.values:
            raise FileNotFoundError(2, "The system cannot find the file specified")
        return key.values[name]


def test_registry_sync_roots_reads_tenant_folders_and_mount_points(tmp_path, monkeypatch):
    org = tmp_path / "Example Org"
    tree = FakeKey({"Software": FakeKey({
        "Microsoft": FakeKey({"OneDrive": FakeKey({"Accounts": FakeKey({
            "Business1": FakeKey({"Tenants": FakeKey(
                {"Example Org": FakeKey(values={str(org / "Finance - Documents"): (4660, 4),
                                            str(org / "Legal - Shared"): (4660, 4)}),
                 "OneDrive - Example Org": FakeKey(values={str(tmp_path / "OneDrive - Example Org"): (4660, 4)})},
                values={"UpdatedTenantValue": (4660, 4)})}),          # a value that is no folder
            "Personal": FakeKey()})})}),
        "SyncEngines": FakeKey({"Providers": FakeKey({"OneDrive": FakeKey({
            "abc+1": FakeKey(values={"MountPoint": (str(org / "Finance - Documents"), 1)}),
            "def+2": FakeKey(values={"MountPoint": (str(org / "Projects - Documents"), 1)}),
            "ghi": FakeKey(values={"MountPoint": ("relative\\folder", 1)}),        # not a full path: ignored
            "jkl": FakeKey(values={"MountPoint": (7, 4)}),                          # not text: ignored
            "mno": FakeKey()})})})})})
    fake = FakeWinreg(tree)
    monkeypatch.setitem(sys.modules, "winreg", fake)
    assert places._registry_sync_roots() == [org / "Finance - Documents", org / "Legal - Shared",
                                             tmp_path / "OneDrive - Example Org", org / "Projects - Documents"]
    monkeypatch.setitem(sys.modules, "winreg", FakeWinreg(FakeKey()))        # no OneDrive on this PC
    assert places._registry_sync_roots() == []


def test_registry_sync_roots_never_fail(monkeypatch):
    class Broken:
        HKEY_CURRENT_USER = "HKCU"

        def OpenKey(self, *args):
            raise PermissionError(5, "Access is denied")
    monkeypatch.setitem(sys.modules, "winreg", Broken())
    assert places._registry_sync_roots() == []


def test_the_system_drive_is_fixed():
    assert places.drive_type(os.environ["SystemDrive"] + "\\") == "fixed"


def test_long_path_forms_read_like_plain_paths(tmp_path, monkeypatch):
    assert places.drive_type("\\\\?\\" + os.environ["SystemDrive"] + "\\Users") == "fixed"
    assert places.drive_type("\\\\?\\UNC\\server\\share\\x") == "remote"
    assert places.drive_type("//server/share/x") == "remote"
    assert places.drive_type("\\\\?\\Volume{00000000-0000-0000-0000-000000000000}\\x") == "unknown"
    monkeypatch.setenv("OneDriveCommercial", str(tmp_path / "od"))
    assert places.storage_problem("\\\\?\\" + str(tmp_path / "od" / "x")) == "inside OneDrive"


# ---------------------------------------------------------------------------
# the app folder and the folders Windows knows
# ---------------------------------------------------------------------------

def test_app_dir_keeps_the_drive_letter_and_share_it_was_started_from():
    assert config.app_dir_from(r"X:\SAM Daybook\daybook\config.py") == Path(r"X:\SAM Daybook")
    assert config.app_dir_from(r"\\server\share\SAM Daybook\daybook\config.py") == Path(r"\\server\share\SAM Daybook")


def test_known_folders_follow_windows():
    programs = places.programs_folder()         # the Start menu's Programs folder
    assert programs.name == "Programs" and places.startup_folder() == programs / "Startup"
    assert places.documents_folder().name == "Documents" and places.desktop_folder().name == "Desktop"
    assert (shortcuts.desktop_folder, shortcuts.startup_folder) == (places.desktop_folder, places.startup_folder)
