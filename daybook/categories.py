"""Categories: vendors and topics (SPEC section 8.1, CONTRACTS section 6).

Names and aliases are unique case-insensitively across all categories, enforced
through the category_names table (key text.name_key). A rename rewrites the tokens
in stored bodies; new names and aliases recompute the days whose tags now resolve.

Rescan only lists the immediate subfolders of the Vendors root. It never creates,
renames, moves, or deletes anything on disk.
"""
from __future__ import annotations

import json
import logging
import os
import zlib
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from . import dates, parse, search
from .events import Change
from .text import collapse_ws, name_key, scrub_dashes, split_folder_name

log = logging.getLogger("daybook.categories")

KINDS = ("vendor", "topic")
SOURCES = ("folder", "seed", "user")
SEED_PEOPLE_SOURCES = ("core_md", "matrix_contacts")   # people.SOURCES a seed writes (people.py imports this module)
# rescan's skip reason when the Vendors folder that is set cannot be listed
NO_VENDORS_FOLDER = ("The Vendors folder does not exist on this PC: {path}. Pick a folder in Settings, Paths, or clear "
                     "the field if you do not keep vendor folders.")
# update_category's answer when a vendor with a folder is set to topic (its folder and notes file stay mapped)
VENDOR_WITH_FOLDER = "A vendor with a folder stays a vendor. Hide it instead."


class NameTaken(ValueError):
    """A category name or alias is already used by another category (case-insensitive)."""


# ---------------------------------------------------------------------------
# Rows and dicts
# ---------------------------------------------------------------------------

def color_for(name: str) -> int:
    """Stable palette index 0..9 for a new category."""
    return zlib.crc32(name_key(name).encode()) % 10


def _aliases(value: Any) -> List[str]:
    if isinstance(value, (list, tuple)):
        return [str(a) for a in value]
    try:
        loaded = json.loads(value or "[]")
    except (TypeError, ValueError):
        return []
    return [str(a) for a in loaded] if isinstance(loaded, list) else []


def category_dict(row: Any) -> Dict[str, Any]:
    """Category shape of CONTRACTS section 5."""
    return {
        "id": row["id"], "name": row["name"], "kind": row["kind"], "aliases": _aliases(row["aliases"]),
        "folder_path": row["folder_path"], "folder_name": row["folder_name"],
        "notes_filename": row["notes_filename"], "sync_enabled": bool(row["sync_enabled"]),
        "color": int(row["color"]), "pinned": bool(row["pinned"]), "hidden": bool(row["hidden"]),
        "folder_missing": bool(row["folder_missing"]), "source": row["source"],
        "token": parse.format_category_token(row["name"]),
    }


def _cat_id(cat_id: Any) -> int:
    try:
        return int(cat_id)
    except (TypeError, ValueError):
        raise LookupError("Category not found") from None


def _row(conn, cat_id: int) -> Any:
    return conn.execute("SELECT * FROM categories WHERE id=?", (cat_id,)).fetchone()


def list_categories(ctx, include_hidden: bool = True) -> List[Dict[str, Any]]:
    """Every category in name order."""
    where = "" if include_hidden else " WHERE hidden = 0"
    return [category_dict(r) for r in ctx.db.all(f"SELECT * FROM categories{where} ORDER BY name COLLATE NOCASE, id")]


def get_category(ctx, cat_id: Any) -> Optional[Dict[str, Any]]:
    try:
        cid = int(cat_id)
    except (TypeError, ValueError):
        return None
    row = ctx.db.one("SELECT * FROM categories WHERE id=?", (cid,))
    return category_dict(row) if row is not None else None


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------

def _clean(name: Any) -> str:
    return collapse_ws(str(name or ""))


def _check_name(name: Any) -> str:
    name = _clean(name)
    if not parse.valid_name(name):
        raise ValueError("Names must be 1 to 120 characters without brackets or line breaks")
    return name


def _owner(conn, name: str) -> Any:
    """The category using name as its name or an alias (row plus is_alias), or None."""
    return conn.execute(
        "SELECT c.*, n.is_alias AS is_alias FROM category_names n JOIN categories c ON c.id = n.category_id"
        " WHERE n.name_key=?", (name_key(name),)).fetchone()


def _ensure_free(conn, names: Iterable[str], cat_id: Optional[int] = None) -> None:
    for n in names:
        owner = _owner(conn, n)
        if owner is not None and owner["id"] != cat_id:
            raise NameTaken(f"{scrub_dashes(n)} is already used by {scrub_dashes(owner['name'])}.")


def _clean_aliases(values: Any, name: str) -> List[str]:
    """Valid, de-duplicated aliases. An alias equal to the name (case-insensitive) is left out."""
    if isinstance(values, str):
        values = values.split(",")
    out, keys = [], {name_key(name)}
    for value in values or []:
        alias = _clean(value)
        if not alias:
            continue
        if not parse.valid_name(alias):
            raise ValueError(f"Alias {scrub_dashes(alias)} is not a valid name")
        if name_key(alias) not in keys:
            keys.add(name_key(alias))
            out.append(alias)
    return out


def _write_names(conn, cat_id: int, name: str, aliases: List[str]) -> None:
    conn.execute("DELETE FROM category_names WHERE category_id=?", (cat_id,))
    conn.execute("INSERT INTO category_names(name_key, category_id, is_alias) VALUES(?,?,0)", (name_key(name), cat_id))
    conn.executemany("INSERT INTO category_names(name_key, category_id, is_alias) VALUES(?,?,1)",
                     [(name_key(a), cat_id) for a in aliases])


def _insert(conn, name: Any, kind: str, *, aliases: Iterable[str] = (), folder_path: Optional[str] = None,
            folder_name: Optional[str] = None, source: str = "user") -> int:
    name = _check_name(name)
    if kind not in KINDS:
        raise ValueError("Kind must be vendor or topic")
    if source not in SOURCES:
        raise ValueError("Source must be folder, seed, or user")
    aliases = _clean_aliases(list(aliases), name)
    _ensure_free(conn, [name] + aliases)
    now = dates.now_iso()
    cur = conn.execute(
        "INSERT INTO categories(name, kind, aliases, folder_path, folder_name, notes_filename, sync_enabled, color,"
        " pinned, hidden, folder_missing, source, created_at, updated_at) VALUES(?,?,?,?,?,NULL,?,?,0,0,0,?,?,?)",
        (name, kind, json.dumps(aliases), folder_path, folder_name, 1 if kind == "vendor" else 0,
         color_for(name), source, now, now))
    cid = int(cur.lastrowid)
    _write_names(conn, cid, name, aliases)
    search.index_category(conn, _row(conn, cid))
    return cid


def _add_alias(conn, cat_id: int, alias: str) -> bool:
    """Add an alias when it is valid and free. True when added."""
    alias = _clean(alias)
    row = _row(conn, cat_id)
    if (not alias or not parse.valid_name(alias) or name_key(alias) == name_key(row["name"])
            or _owner(conn, alias) is not None):
        return False
    aliases = _aliases(row["aliases"]) + [alias]
    conn.execute("UPDATE categories SET aliases=?, updated_at=? WHERE id=?",
                 (json.dumps(aliases), dates.now_iso(), cat_id))
    conn.execute("INSERT INTO category_names(name_key, category_id, is_alias) VALUES(?,?,1)", (name_key(alias), cat_id))
    search.index_category(conn, _row(conn, cat_id))
    return True


def _drop_alias(conn, cat_id: int, alias: str) -> None:
    """Remove one alias from a category: the names table, its aliases list, and the search index."""
    row = _row(conn, cat_id)
    key = name_key(alias)
    kept = [a for a in _aliases(row["aliases"]) if name_key(a) != key]
    conn.execute("UPDATE categories SET aliases=?, updated_at=? WHERE id=?", (json.dumps(kept), dates.now_iso(), cat_id))
    conn.execute("DELETE FROM category_names WHERE name_key=? AND category_id=? AND is_alias=1", (key, cat_id))
    search.index_category(conn, _row(conn, cat_id))


def _alias_from_own_folder(owner: Any, name: str) -> bool:
    """True when name is owner's alias taken from its own folder's parenthetical
    ("Meridian" of the folder "Graniteview (Meridian)"), not one a user typed."""
    folder = owner["folder_name"]
    if not owner["is_alias"] or not folder:
        return False
    alias = split_folder_name(folder)[1]
    return bool(alias) and name_key(alias) == name_key(name)


def _finish(ctx, conn, names: Iterable[str], ids: Iterable[int], written: Iterable[str] = ()) -> Change:
    """Inside the transaction: recompute days whose tags resolve differently now. Returns the Change."""
    store = ctx.store
    live, days = store.live_written(conn, written)
    days |= store.days_with_token_in(conn, list(names))
    change = store.recompute_in_tx(conn, days, live) if days else Change()
    change.categories_meta = True
    change.category_ids |= set(ids)
    return change


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------

def create_category(ctx, name: Any, kind: str = "topic", *, aliases: Iterable[str] = (),
                    folder_path: Optional[str] = None, folder_name: Optional[str] = None,
                    source: str = "user") -> Dict[str, Any]:
    """New category; earlier tags that used this name or an alias attach to it."""
    with ctx.db.tx() as conn:
        cid = _insert(conn, name, kind, aliases=aliases, folder_path=folder_path, folder_name=folder_name,
                      source=source)
        row = _row(conn, cid)
        change = _finish(ctx, conn, [row["name"]] + _aliases(row["aliases"]), [cid])
    ctx.events.publish(change)
    return get_category(ctx, cid)


def update_category(ctx, cat_id: Any, patch: Dict[str, Any]) -> Dict[str, Any]:
    """Patch keys: name, aliases, kind, color, pinned, hidden, sync_enabled (others are ignored).

    A rename rewrites the old name's and aliases' tokens in every stored body. Names or
    aliases that are new, or removed, recompute the days that use them. kind: a topic can
    always become a vendor (no folder needed); a vendor goes back to topic only while it
    has no folder (VENDOR_WITH_FOLDER otherwise). A new kind starts with that kind's
    sync_enabled, as a new category does, unless the patch sets sync_enabled too. The
    change names the category, so its library file in the folder Claude reads moves.
    """
    if not isinstance(patch, dict):
        raise ValueError("Send the changes as an object")
    with ctx.db.tx() as conn:
        row = _row(conn, _cat_id(cat_id))
        if row is None:
            raise LookupError("Category not found")
        cid = row["id"]
        old_name, old_aliases = row["name"], _aliases(row["aliases"])
        name = _check_name(patch["name"]) if "name" in patch else old_name
        aliases = _clean_aliases(patch["aliases"] if "aliases" in patch else old_aliases, name)
        _ensure_free(conn, [name] + aliases, cid)
        kind = patch["kind"] if "kind" in patch else row["kind"]
        if kind not in KINDS:
            raise ValueError("Kind must be vendor or topic")
        if kind == "topic" and row["kind"] == "vendor" and row["folder_path"]:
            raise ValueError(VENDOR_WITH_FOLDER)
        color = row["color"]
        if "color" in patch:
            try:
                color = int(patch["color"])
            except (TypeError, ValueError):
                raise ValueError("Color must be a number from 0 to 9") from None
            if not 0 <= color <= 9:
                raise ValueError("Color must be a number from 0 to 9")
        flags = [_flag(patch[k]) if k in patch else row[k] for k in ("pinned", "hidden", "sync_enabled")]
        if kind != row["kind"] and "sync_enabled" not in patch:
            flags[2] = 1 if kind == "vendor" else 0
        conn.execute("UPDATE categories SET name=?, aliases=?, kind=?, color=?, pinned=?, hidden=?, sync_enabled=?,"
                     " updated_at=? WHERE id=?", (name, json.dumps(aliases), kind, color, *flags, dates.now_iso(), cid))
        _write_names(conn, cid, name, aliases)
        search.index_category(conn, _row(conn, cid))
        written: Set[str] = set()
        if name != old_name:
            written = ctx.store.rewrite_category_bodies(conn, [old_name] + old_aliases, name)
        old_keys = {name_key(n) for n in [old_name] + old_aliases}
        new_keys = {name_key(n) for n in [name] + aliases}
        touched = [n for n in [name] + aliases if name_key(n) not in old_keys]
        touched += [n for n in [old_name] + old_aliases if name_key(n) not in new_keys]
        change = _finish(ctx, conn, touched, [cid], written)
    ctx.events.publish(change)
    return get_category(ctx, cid)


def _flag(value: Any) -> int:
    if isinstance(value, str):
        return 1 if value.strip().lower() in ("1", "true", "yes", "on") else 0
    return 1 if value else 0


def _path_key(path: Any) -> str:
    return os.path.normcase(os.path.abspath(str(path))).lower()


def _clean_path(value: Any) -> str:
    """A typed or pasted folder path; Explorer's "Copy as path" wraps it in quotes."""
    return str(value or "").strip().strip('"').strip()


def _seed_link(person: Any) -> bool:
    """True when a person's linked vendor came from a seed (people.seed, or a rescan moving a seeded link
    with its alias): source core_md or matrix_contacts and vendor_category_id not edited by hand
    (locked_fields). A person added by hand (manual, inline) or whose linked vendor was edited is not."""
    if person["source"] not in SEED_PEOPLE_SOURCES:
        return False
    try:
        locked = json.loads(person["locked_fields"] or "[]")
    except (TypeError, ValueError):
        return False                                    # unreadable: treat it as the user's
    return isinstance(locked, list) and "vendor_category_id" not in locked


def _empty_folder_category(conn, row: Any) -> bool:
    """A vendor that a rescan made for a folder and that holds nothing yet: no tagged block
    (live or deleted), no manual feed link, no person linked by hand, and no notes file written.

    A renamed vendor folder gets one of these before the user can Remap the old vendor to
    it; Remap may take the folder over and drop it (SPEC 8.1). People the seed linked to it
    are not content of the user's: they follow the folder (remap_folder).
    """
    cid = row["id"]
    if row["source"] != "folder" or row["notes_filename"]:
        return False
    checks = ("SELECT 1 FROM block_categories WHERE category_id=?",
              "SELECT 1 FROM feed_links WHERE category_id=? AND mode IN ('link', 'unlink')",
              "SELECT 1 FROM sync_state WHERE category_id=? AND written_hash IS NOT NULL")
    if any(conn.execute(sql + " LIMIT 1", (cid,)).fetchone() for sql in checks):
        return False
    linked = conn.execute("SELECT source, locked_fields FROM people WHERE vendor_category_id=?", (cid,)).fetchall()
    return all(_seed_link(p) for p in linked)


def remap_folder(ctx, cat_id: Any, folder_path: Any) -> Dict[str, Any]:
    """Point a category at a folder directly inside the Vendors root (the Remap action).

    A folder already mapped to another category is refused, except for the case Remap is
    for: a vendor whose folder went missing takes a folder that a rescan gave an empty
    category of its own (the vendor folder was renamed); that empty category is dropped,
    and the people the seed linked to it are linked to this vendor instead. Example: after
    "Graniteview (Meridian)" is renamed "Meridian", the rescan makes Meridian a vendor and moves
    the contacts filed under Meridian to it; Remap of Graniteview brings them back with the folder.
    """
    root = str(ctx.settings.get("vendors_root") or "")
    text = _clean_path(folder_path)
    path = os.path.abspath(text) if text else ""
    if not path or not os.path.isdir(path):
        raise ValueError("That folder was not found")
    if not root or _path_key(os.path.dirname(path)) != _path_key(root):
        raise ValueError("Pick a folder directly inside the Vendors folder")
    dropped: Optional[int] = None
    relinked = 0
    with ctx.db.tx() as conn:
        row = _row(conn, _cat_id(cat_id))
        if row is None:
            raise LookupError("Category not found")
        stranded = row["kind"] == "vendor" and bool(row["folder_path"]) and (
            bool(row["folder_missing"]) or not os.path.isdir(row["folder_path"]))
        for other in conn.execute("SELECT * FROM categories WHERE folder_path IS NOT NULL").fetchall():
            if other["id"] != row["id"] and _path_key(other["folder_path"]) == _path_key(path):
                if not (stranded and _empty_folder_category(conn, other)):
                    raise ValueError(f"That folder is already mapped to {scrub_dashes(other['name'])}")
                dropped = other["id"]
        if dropped is not None:
            # only seed links are left on it (_empty_folder_category); move them first, since deleting the
            # category would clear them (people.vendor_category_id is ON DELETE SET NULL)
            relinked = conn.execute("UPDATE people SET vendor_category_id=?, updated_at=? WHERE vendor_category_id=?",
                                    (row["id"], dates.now_iso(), dropped)).rowcount
            conn.execute("DELETE FROM categories WHERE id=?", (dropped,))     # names, links, state cascade
            search.remove_category(conn, dropped)
            log.info("remap: dropped empty category %s made for %s", dropped, os.path.basename(path))
        sync = 1 if row["kind"] == "topic" else row["sync_enabled"]
        conn.execute("UPDATE categories SET kind='vendor', folder_path=?, folder_name=?, folder_missing=0,"
                     " sync_enabled=?, updated_at=? WHERE id=?",
                     (path, os.path.basename(path), sync, dates.now_iso(), row["id"]))
    ctx.events.publish(Change(categories_meta=True, category_ids={row["id"]}, people=relinked > 0))
    return get_category(ctx, row["id"])


# ---------------------------------------------------------------------------
# Rescan and seeds
# ---------------------------------------------------------------------------

def _list_folders(root: str) -> Optional[List[Tuple[str, str]]]:
    """Immediate subfolders of root as (name, absolute path), or None when root cannot be listed."""
    if not root:
        return None
    try:
        out = []
        with os.scandir(root) as entries:
            for entry in entries:
                try:
                    if entry.is_dir():
                        out.append((entry.name, os.path.abspath(entry.path)))
                except OSError:
                    continue
        return out
    except OSError:
        return None


def _skip_reason(folder: str, hidden: Set[str]) -> Optional[str]:
    if folder.startswith("_"):
        return "Starts with an underscore"
    if folder.startswith("."):
        return "Starts with a period"
    if folder != folder.rstrip(". "):
        # Windows paths drop a trailing period or space, so such a folder can never be reached
        return "Folder name ends with a period or space"
    if name_key(folder) in hidden:
        return "Hidden in Settings"
    return None


def _stranded_owner(conn, folder: str, display: str, present: Set[str], moved: Set[int], by_name: bool) -> Any:
    """The vendor whose mapped folder is gone and that this folder belongs to, or None.

    by_name False: the vendor whose folder had this same name (the Vendors root moved).
    by_name True: the display name or the whole folder name as the vendor's name or alias
    (the folder was renamed, for example Quillstream to Quillstream (Osprey)). An alias that is
    the parenthetical of the vendor's own folder name never claims a folder: a folder named
    exactly that ("Meridian" while Graniteview's folder is "Graniteview (Meridian)") is another
    vendor, and the takeover rule in _map_new_folder gives it the name. Seeded and typed
    aliases still find a renamed folder.
    """
    def stranded(row: Any) -> bool:
        return (row is not None and row["kind"] == "vendor" and row["folder_path"]
                and row["id"] not in moved and _path_key(row["folder_path"]) not in present)

    if not by_name:
        for row in conn.execute("SELECT * FROM categories WHERE kind='vendor' AND folder_path IS NOT NULL"
                                " ORDER BY id").fetchall():
            if row["folder_name"] and name_key(row["folder_name"]) == name_key(folder) and stranded(row):
                return row
        return None
    for name in (display, _clean(folder)):
        if parse.valid_name(name):
            owner = _owner(conn, name)
            if owner is not None and _alias_from_own_folder(owner, name):
                continue
            if stranded(owner):
                return owner
    return None


def _restore(conn, folder: str, path: str, by_name: bool, result: Dict[str, Any], ids: Set[int],
             names: List[str], present: Set[str], moved: Set[int]) -> bool:
    """Give an unmapped folder back to the vendor whose folder is gone (see _stranded_owner). True when it did."""
    display, alias = split_folder_name(folder)
    stray = _stranded_owner(conn, folder, display, present, moved, by_name)
    if stray is None:
        return False
    conn.execute("UPDATE categories SET folder_path=?, folder_name=?, folder_missing=0, updated_at=? WHERE id=?",
                 (path, folder, dates.now_iso(), stray["id"]))
    moved.add(stray["id"])
    if alias and _add_alias(conn, stray["id"], alias):
        names.append(alias)
    result["restored"].append(stray["name"])
    ids.add(stray["id"])
    return True


def _relink_people(conn, alias: str, old_id: int, new_id: int) -> List[int]:
    """People the seed linked to old_id through alias (their org is alias) move to new_id.

    Only links a seed made: a person added by hand (source manual or inline) or whose
    linked vendor was edited by hand (locked_fields) keeps the link. Returns the ids moved.
    """
    key = name_key(alias)
    moved: List[int] = []
    for row in conn.execute("SELECT id, org, source, locked_fields FROM people WHERE vendor_category_id=?",
                            (old_id,)).fetchall():
        if name_key(row["org"] or "") != key or not _seed_link(row):
            continue
        conn.execute("UPDATE people SET vendor_category_id=?, updated_at=? WHERE id=?",
                     (new_id, dates.now_iso(), row["id"]))
        moved.append(int(row["id"]))
    return moved


def _map_new_folder(conn, folder: str, path: str, result: Dict[str, Any], ids: Set[int], names: List[str],
                    relinked: List[int]) -> None:
    """Map one unmapped folder that no vendor took back: convert a folderless category of that
    name, or add a vendor (taking the name from another vendor's folder parenthetical alias)."""
    display, alias = split_folder_name(folder)
    taken_from: Optional[int] = None
    owner = _owner(conn, display) if parse.valid_name(display) else None
    if owner is not None and _alias_from_own_folder(owner, display):
        # A folder named exactly this wins over another vendor's alias taken from its folder's parenthetical
        # ("Meridian" over "Graniteview (Meridian)"), whichever folder is scanned first. Tags resolve again in _finish.
        _drop_alias(conn, owner["id"], display)
        ids.add(owner["id"])
        taken_from = owner["id"]
        log.info("alias %s moved from %s to the folder of that name", display, owner["name"])
        owner = None
    if owner is not None and not owner["is_alias"] and not owner["folder_path"]:
        # a vendor folder wins over a seeded topic: the topic becomes the vendor (same id)
        sync = 1 if owner["kind"] == "topic" else owner["sync_enabled"]
        conn.execute("UPDATE categories SET kind='vendor', folder_path=?, folder_name=?, folder_missing=0,"
                     " sync_enabled=?, updated_at=? WHERE id=?", (path, folder, sync, dates.now_iso(), owner["id"]))
        if alias and _add_alias(conn, owner["id"], alias):
            names.append(alias)
        result["converted"].append(owner["name"])
        ids.add(owner["id"])
        return
    if owner is not None:
        # the display name is taken: use the whole folder name when that is free (Lumenfold (Fennick Software Supply))
        full = _clean(folder)
        if name_key(full) == name_key(display) or not parse.valid_name(full) or _owner(conn, full) is not None:
            reason = f"Name already used by {scrub_dashes(owner['name'])}"
            result["skipped"].append({"folder": folder, "reason": reason})
            return
        display = full
    if not parse.valid_name(display):
        result["skipped"].append({"folder": folder, "reason": "Folder name cannot be a category name"})
        return
    cid = _insert(conn, display, "vendor", folder_path=path, folder_name=folder, source="folder")
    names.append(display)
    if alias and _add_alias(conn, cid, alias):
        names.append(alias)
    result["added"].append(display)
    ids.add(cid)
    if taken_from is not None:
        found = _relink_people(conn, display, taken_from, cid)
        if found:
            log.info("%d people linked through the alias %s moved to the new vendor", len(found), display)
            relinked.extend(found)


def rescan_vendors(ctx) -> Dict[str, Any]:
    """Map new vendor folders, flag missing ones, and clear the flag when they return.

    A vendor whose folder was renamed (same display name) or whose Vendors root moved
    (same folder name) keeps its id and takes the folder back ("restored"). Every such
    restore runs before any folder is added or converted, the same folder name before
    the display name, so the order of the folder names never decides who gets a folder.
    When the Vendors root itself cannot be listed, nothing is flagged: the folders are
    not known to be gone, and vendor sync retries an unreachable root on its own. With no
    Vendors folder set (not set up) there is nothing to scan: nothing changes, nothing is
    skipped, and nothing is logged.
    """
    root = str(ctx.settings.get("vendors_root") or "").strip()
    result: Dict[str, Any] = {"added": [], "missing": [], "converted": [], "skipped": [], "restored": []}
    if not root:
        return result
    hidden = {name_key(h) for h in (ctx.settings.get("hidden_folders") or []) if isinstance(h, str)}
    folders = _list_folders(root)
    if folders is None:
        result["skipped"].append({"folder": root, "reason": NO_VENDORS_FOLDER.format(path=root)})
        log.info("vendor rescan: the Vendors folder cannot be listed; nothing changed")
        return result
    present = {_path_key(path) for _, path in folders}
    ids: Set[int] = set()
    moved: Set[int] = set()
    names: List[str] = []
    relinked: List[int] = []
    change = Change()
    with ctx.db.tx() as conn:
        rows = conn.execute("SELECT * FROM categories").fetchall()
        mapped = {_path_key(r["folder_path"]): r for r in rows if r["folder_path"]}
        pending: List[Tuple[str, str]] = []
        for folder, path in sorted(folders, key=lambda f: (name_key(f[0]), f[0])):
            row = mapped.get(_path_key(path))
            if row is not None:
                if row["folder_missing"]:
                    conn.execute("UPDATE categories SET folder_missing=0, updated_at=? WHERE id=?",
                                 (dates.now_iso(), row["id"]))
                    result["restored"].append(row["name"])
                    ids.add(row["id"])
                continue
            reason = _skip_reason(folder, hidden)
            if reason:
                result["skipped"].append({"folder": folder, "reason": reason})
                continue
            pending.append((folder, path))
        # vendors whose folder is gone take theirs back first: same folder name (the root moved), then
        # their name (a renamed folder); only then are the other folders converted or added
        for by_name in (False, True):
            pending = [(folder, path) for folder, path in pending
                       if not _restore(conn, folder, path, by_name, result, ids, names, present, moved)]
        for folder, path in pending:
            _map_new_folder(conn, folder, path, result, ids, names, relinked)
        for r in rows:
            if r["id"] in moved:
                continue
            if r["folder_path"] and not r["folder_missing"] and _path_key(r["folder_path"]) not in present:
                conn.execute("UPDATE categories SET folder_missing=1, updated_at=? WHERE id=?",
                             (dates.now_iso(), r["id"]))
                result["missing"].append(r["name"])
                ids.add(r["id"])
        if ids:
            change = _finish(ctx, conn, names, ids)
        change.people = change.people or bool(relinked)
    ctx.events.publish(change)
    log.info("vendor rescan: %s", {k: len(v) for k, v in result.items()})
    return result


def seed_topics(ctx) -> List[str]:
    """Add the profile's seed topics (none for a real profile), skipping any that collide
    with an existing name or alias."""
    added: List[str] = []
    ids: Set[int] = set()
    change = Change()
    with ctx.db.tx() as conn:
        for name in ctx.profile.seed_topics:
            if _owner(conn, name) is None:
                ids.add(_insert(conn, name, "topic", source="seed"))
                added.append(name)
        if ids:
            change = _finish(ctx, conn, added, ids)
    ctx.events.publish(change)
    return added


def seed_aliases(ctx) -> List[str]:
    """For each of the profile's alias groups (none for a real profile) matched by exactly one category, add the
    group's other names as aliases."""
    added: List[str] = []
    ids: Set[int] = set()
    change = Change()
    with ctx.db.tx() as conn:
        for group in ctx.profile.alias_groups:
            owners = {o["id"] for o in (_owner(conn, n) for n in group) if o is not None}
            if len(owners) != 1:
                continue
            cid = owners.pop()
            for name in group:
                if _add_alias(conn, cid, name):
                    added.append(name)
                    ids.add(cid)
        if ids:
            change = _finish(ctx, conn, added, ids)
    ctx.events.publish(change)
    return added


def first_run(ctx) -> Dict[str, Any]:
    """Once per database (setting seed_v1_done): rescan vendors, then the profile's seed topics (none for
    a real profile), then alias groups."""
    if ctx.settings.get("seed_v1_done"):
        return {"skipped": True, "rescan": None, "topics": [], "aliases": []}
    rescan = rescan_vendors(ctx)
    topics = seed_topics(ctx)
    aliases = seed_aliases(ctx)
    ctx.settings.set("seed_v1_done", True)
    return {"skipped": False, "rescan": rescan, "topics": topics, "aliases": aliases}
