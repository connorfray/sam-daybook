"""Build or reset the acceptance profile folder, <app>\\_acceptance.

Creates a fake Vendors root (Quillstream, Kestrelware, Mossgate (Talmere)) and test copies of
the tracker, contract matrix, and people seed with tests/builders.py. Nothing
outside _acceptance is read or written.

    .venv\\Scripts\\python.exe scripts\\setup_acceptance.py            build (keeps existing data)
    .venv\\Scripts\\python.exe scripts\\setup_acceptance.py --reset    delete _acceptance, then build fresh
    .venv\\Scripts\\python.exe scripts\\setup_acceptance.py --remove   delete _acceptance only

Then run: .venv\\Scripts\\python.exe -m daybook --profile acceptance
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from daybook import config, dates  # noqa: E402
from daybook.__main__ import InstanceLock  # noqa: E402
from tests import builders  # noqa: E402


def acceptance_dir() -> Path:
    """The one folder this script may delete, after checking it is <app>\\_acceptance."""
    target = config.ACCEPTANCE_ROOT
    if target.name != "_acceptance" or target.resolve().parent != APP_DIR.resolve():
        raise SystemExit(f"Refusing: {target} is not {APP_DIR / '_acceptance'}")
    if target.is_symlink() or (target.exists() and os.path.isjunction(target)):
        raise SystemExit(f"Refusing: {target} is a link")
    return target


def ensure_not_running() -> None:
    """Refuse to delete while the acceptance app holds its instance lock."""
    lock_path = config.acceptance_profile().lock_path
    if not lock_path.exists():
        return
    lock = InstanceLock(lock_path)
    if not lock.acquire():
        raise SystemExit("SAM Daybook is running with the acceptance profile. Quit it first.")
    lock.release()


def remove() -> None:
    target = acceptance_dir()
    if not target.exists():
        print(f"Nothing to delete: {target} does not exist")
        return
    ensure_not_running()
    shutil.rmtree(target)
    print(f"Deleted {target}")


def build() -> None:
    target = acceptance_dir()
    builders.build_profile_sources(target, today=dates.today())
    print(f"Built {target}")
    print(f"  Vendors: {', '.join(builders.VENDOR_FOLDERS)}")
    print(f"  Sources: {target / 'sources'}")
    print("Run: .venv\\Scripts\\python.exe -m daybook --profile acceptance")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Build or reset the SAM Daybook acceptance profile folder.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--reset", action="store_true", help="delete _acceptance, then build it fresh")
    group.add_argument("--remove", action="store_true", help="delete _acceptance and stop")
    args = parser.parse_args(argv)
    if args.reset or args.remove:
        remove()
    if not args.remove:
        build()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
