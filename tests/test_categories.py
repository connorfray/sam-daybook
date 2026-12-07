"""Categories: CRUD, uniqueness, aliases, rename rewriting, rescan, seeds (SPEC 8.1)."""
from __future__ import annotations

import os
import time
import zlib
from pathlib import Path

import pytest

from daybook import categories
from daybook.categories import NameTaken
from daybook.text import name_key

DAY = "2026-11-03"
PAST = "2026-10-28"


def move_folder(src: Path, dst: Path) -> None:
    """os.rename, retried for up to 3 s: a virus scanner may still hold a file the test profile just
    wrote (Kestrelware MSA.pdf), and Windows then refuses to rename its folder (access denied)."""
    deadline = time.monotonic() + 3
    while True:
        try:
            os.rename(src, dst)
            return
        except PermissionError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)


def up(bid, body, parent=None, pos=1.0, base=None, **fields):
    block = {"id": bid, "parent_id": parent, "position": pos, "body": body, "private": False,
             "collapsed": False, "task_ref": None, "conflict_of": None}
    block.update(fields)
    return {"op": "upsert", "base": base, "block": block}


def snapshot(root: Path) -> dict:
    """Every path under root with kind, size, and modified time."""
    out = {}
    for p in sorted(root.rglob("*")):
        st = p.stat()
        out[str(p.relative_to(root))] = (p.is_dir(), 0 if p.is_dir() else st.st_size, st.st_mtime_ns)
    return out


def names(ctx):
    return {c["name"]: c for c in categories.list_categories(ctx)}


@pytest.fixture
def vendors(ctx) -> Path:
    return Path(ctx.settings.get("vendors_root"))


@pytest.fixture
def changes(ctx):
    got = []
    ctx.events.subscribe(got.append)
    return got


def test_create_category_shape(ctx, changes):
    cat = categories.create_category(ctx, "  Cloud   suite rollout ")
    assert cat["name"] == "Cloud suite rollout"
    assert cat["kind"] == "topic" and cat["source"] == "user" and cat["sync_enabled"] is False
    assert cat["token"] == "@[Cloud suite rollout]"
    assert cat["color"] == zlib.crc32(name_key("Cloud suite rollout").encode()) % 10
    assert set(cat) == {"id", "name", "kind", "aliases", "folder_path", "folder_name", "notes_filename",
                        "sync_enabled", "color", "pinned", "hidden", "folder_missing", "source", "token"}
    vendor = categories.create_category(ctx, "Driftline", "vendor", aliases=["DDOG"])
    assert vendor["sync_enabled"] is True and vendor["token"] == "@Driftline" and vendor["aliases"] == ["DDOG"]
    assert changes[-1].categories_meta is True and vendor["id"] in changes[-1].category_ids
    assert categories.get_category(ctx, vendor["id"]) == vendor
    assert categories.get_category(ctx, 99999) is None and categories.get_category(ctx, "x") is None


def test_names_and_aliases_are_unique_case_insensitively(ctx):
    categories.create_category(ctx, "Quillstream", "vendor", aliases=["Osprey"])
    for name, aliases in [("quillstream", ()), ("OSPREY", ()), ("Other", ["QUILLSTREAM"]), ("Other", ["osprey"])]:
        with pytest.raises(NameTaken):
            categories.create_category(ctx, name, aliases=aliases)
    assert issubclass(NameTaken, ValueError)
    assert list(names(ctx)) == ["Quillstream"]


def test_messages_built_from_user_text_have_no_em_dash(ctx):
    from daybook.text import has_forbidden_dash
    name = "Acme " + chr(0x2014) + " Corp"
    categories.create_category(ctx, name, "vendor")
    with pytest.raises(NameTaken) as info:
        categories.create_category(ctx, name.upper())
    assert not has_forbidden_dash(str(info.value)) and "Acme, Corp" in str(info.value)


def test_aliases_equal_to_the_name_or_repeated_are_dropped(ctx):
    cat = categories.create_category(ctx, "RuneHall", "vendor", aliases=["Runehall", "PD", "pd", " "])
    assert cat["aliases"] == ["PD"]


def test_invalid_names_and_kinds(ctx):
    for bad in ["", "   ", "x" * 121, "has [bracket]", None]:
        with pytest.raises(ValueError):
            categories.create_category(ctx, bad)
    assert categories.create_category(ctx, "line\nbreak")["name"] == "line break"     # whitespace collapses
    with pytest.raises(ValueError):
        categories.create_category(ctx, "Fine", "planet")
    with pytest.raises(ValueError):
        categories.create_category(ctx, "Fine", aliases=["bad]"])


def test_list_order_and_hidden(ctx):
    for n in ["zeta", "Alpha", "beta"]:
        categories.create_category(ctx, n)
    beta = names(ctx)["beta"]
    categories.update_category(ctx, beta["id"], {"hidden": True, "pinned": True, "color": 7})
    assert [c["name"] for c in categories.list_categories(ctx)] == ["Alpha", "beta", "zeta"]
    assert [c["name"] for c in categories.list_categories(ctx, include_hidden=False)] == ["Alpha", "zeta"]
    beta = categories.get_category(ctx, beta["id"])
    assert (beta["hidden"], beta["pinned"], beta["color"]) == (True, True, 7)
    for bad in (10, -1, "red"):
        with pytest.raises(ValueError):
            categories.update_category(ctx, beta["id"], {"color": bad})
    with pytest.raises(LookupError):
        categories.update_category(ctx, 99999, {"pinned": True})


def test_rename_rewrites_tokens_and_the_timeline_still_shows_them(ctx, store, changes):
    categories.first_run(ctx)
    val = names(ctx)["Quillstream"]
    store.apply_ops(PAST, [up("h", "## @Quillstream call"), up("c", "annual invoicing", "h"),
                           up("gone", "@Quillstream old note", None, 2.0)], "w1")
    store.apply_ops(DAY, [up("d", "@Osprey's quote is in")], "w1")
    gone = store.get_block("gone")
    store.apply_ops(PAST, [{"op": "delete", "id": "gone", "base": gone["updated_at"]}], "w1")
    before = store.get_block("h")["updated_at"]
    changes.clear()
    renamed = categories.update_category(ctx, val["id"], {"name": "Quillstream Corp"})
    assert renamed["name"] == "Quillstream Corp" and renamed["token"] == "@[Quillstream Corp]"
    assert renamed["aliases"] == ["Osprey"] and renamed["id"] == val["id"]
    h = store.get_block("h")
    assert h["body"] == "## @[Quillstream Corp] call" and h["updated_at"] > before
    assert store.get_block("d")["body"] == "@[Quillstream Corp]'s quote is in"
    assert store.get_block("gone")["body"] == "@[Quillstream Corp] old note"      # deleted blocks too
    content = store.category_content(val["id"], include_private=True)
    assert [g["day"] for g in content["timeline"]] == [DAY, PAST]
    assert content["timeline"][1]["entries"][0]["children"][0]["block"]["id"] == "c"
    assert changes[-1].categories_meta and val["id"] in changes[-1].category_ids
    assert {DAY, PAST} <= changes[-1].days
    with pytest.raises(NameTaken):
        categories.update_category(ctx, val["id"], {"name": "kestrelware"})
    assert categories.get_category(ctx, val["id"])["name"] == "Quillstream Corp"
    store.apply_ops(DAY, [up("e", "@[quillstream corp] follow up", None, 2.0)], "w1")
    assert store.get_block("e")["body"] == "@[Quillstream Corp] follow up"


def test_alias_edits_attach_and_detach_earlier_tags(ctx, store):
    tessaly = categories.create_category(ctx, "Tessaly", "vendor")
    store.apply_ops(PAST, [up("a", "@ZM call about seats"), up("b", "@TessalyInfo trial", None, 2.0)], "w1")
    assert store.get_block("a")["categories"] == []
    categories.update_category(ctx, tessaly["id"], {"aliases": ["ZM"]})
    assert store.get_block("a")["categories"] == [{"id": tessaly["id"], "inherited": False}]
    assert store.get_block("b")["categories"] == []
    categories.update_category(ctx, tessaly["id"], {"aliases": "ZM, Tessaly CRM"})        # comma text works too
    assert categories.get_category(ctx, tessaly["id"])["aliases"] == ["ZM", "Tessaly CRM"]
    categories.update_category(ctx, tessaly["id"], {"aliases": []})
    assert store.get_block("a")["categories"] == []
    categories.create_category(ctx, "Tidewell", "vendor")
    with pytest.raises(NameTaken):
        categories.update_category(ctx, tessaly["id"], {"aliases": ["tidewell"]})


def test_rescan_rules_and_disk_untouched(ctx, vendors, tmp_path):
    for folder in ["Lumenfold", "Lumenfold (Fennick Software Supply)", "Emberwick - Hosting", "_Archive", ".hidden", "Old Stuff"]:
        (vendors / folder).mkdir()
    (vendors / "Lumenfold" / "quote.pdf").write_bytes(b"%PDF fake")
    (vendors / "loose file.txt").write_text("not a folder", encoding="utf-8")
    ctx.settings.set("hidden_folders", ["old stuff"])
    before = snapshot(vendors)
    result = categories.rescan_vendors(ctx)
    assert snapshot(vendors) == before                                   # rescan only lists folders
    assert result["added"] == ["Emberwick - Hosting", "Kestrelware", "Lumenfold", "Lumenfold (Fennick Software Supply)", "Mossgate",
                               "Quillstream"]
    assert result["skipped"] == [{"folder": ".hidden", "reason": "Starts with a period"},
                                 {"folder": "_Archive", "reason": "Starts with an underscore"},
                                 {"folder": "Old Stuff", "reason": "Hidden in Settings"}]
    assert result["missing"] == [] and result["converted"] == [] and result["restored"] == []
    cats = names(ctx)
    assert cats["Lumenfold (Fennick Software Supply)"]["aliases"] == ["Fennick Software Supply"]
    assert cats["Lumenfold (Fennick Software Supply)"]["folder_name"] == "Lumenfold (Fennick Software Supply)"
    assert cats["Lumenfold"]["aliases"] == []
    assert cats["Mossgate"]["aliases"] == ["Talmere"] and cats["Mossgate"]["folder_name"] == "Mossgate (Talmere)"
    val = cats["Quillstream"]
    assert (val["kind"], val["source"], val["sync_enabled"], val["folder_missing"]) == ("vendor", "folder", True, False)
    assert os.path.normcase(val["folder_path"]) == os.path.normcase(str(vendors / "Quillstream"))
    assert val["notes_filename"] is None
    again = categories.rescan_vendors(ctx)                               # mapped folders are kept as they are
    assert again["added"] == [] and len(names(ctx)) == 6


def test_folder_that_disappears_and_returns(ctx, vendors, tmp_path, store):
    categories.rescan_vendors(ctx)
    store.apply_ops(DAY, [up("a", "@Kestrelware population basis")], "w1")
    kestrelware = names(ctx)["Kestrelware"]
    parked = tmp_path / "parked"
    parked.mkdir()
    move_folder(vendors / "Kestrelware", parked / "Kestrelware")
    result = categories.rescan_vendors(ctx)
    assert result["missing"] == ["Kestrelware"]
    assert categories.get_category(ctx, kestrelware["id"])["folder_missing"] is True
    assert categories.rescan_vendors(ctx)["missing"] == []               # reported once
    move_folder(parked / "Kestrelware", vendors / "Kestrelware")
    result = categories.rescan_vendors(ctx)
    assert result["restored"] == ["Kestrelware"] and result["added"] == []
    back = categories.get_category(ctx, kestrelware["id"])
    assert back["folder_missing"] is False and back["id"] == kestrelware["id"]
    assert store.get_block("a")["categories"][0]["id"] == kestrelware["id"]


def test_rescan_with_a_missing_root(ctx, tmp_path):
    categories.rescan_vendors(ctx)
    ctx.settings.set("vendors_root", str(tmp_path / "nowhere"))
    result = categories.rescan_vendors(ctx)
    nowhere = str(tmp_path / "nowhere")
    assert result["skipped"] == [{"folder": nowhere, "reason": (
        f"The Vendors folder does not exist on this PC: {nowhere}. Pick a folder in Settings, Paths, or clear the "
        "field if you do not keep vendor folders.")}]
    assert result["missing"] == []                     # an unreachable root says nothing about its folders
    assert not any(c["folder_missing"] for c in categories.list_categories(ctx))


def test_rescan_without_a_vendors_folder_says_how_to_fix(ctx, tmp_path):
    ctx.settings.set("vendors_root", str(tmp_path / "gone"))
    assert "Pick a folder in Settings, Paths" in categories.rescan_vendors(ctx)["skipped"][0]["reason"]


def test_an_unreachable_root_does_not_mark_every_folder_missing(ctx, vendors, tmp_path):
    categories.rescan_vendors(ctx)
    parked = tmp_path / "parked"
    move_folder(vendors, parked)
    try:
        result = categories.rescan_vendors(ctx)
    finally:
        move_folder(parked, vendors)
    assert result["missing"] == []
    assert not any(c["folder_missing"] for c in categories.list_categories(ctx))
    ctx.store.apply_ops(DAY, [up("a", "@Quillstream first note")], "w1")
    assert ctx.sync.sync_one(names(ctx)["Quillstream"]["id"])["status"] == "ok"


def test_a_renamed_folder_with_the_same_display_name_keeps_its_vendor(ctx, vendors, store):
    categories.rescan_vendors(ctx)
    store.apply_ops(DAY, [up("a", "@Quillstream renewal")], "w1")
    val = names(ctx)["Quillstream"]
    move_folder(vendors / "Quillstream", vendors / "Quillstream (Osprey)")
    result = categories.rescan_vendors(ctx)
    assert result["added"] == [] and result["missing"] == [] and result["restored"] == ["Quillstream"]
    cat = categories.get_category(ctx, val["id"])
    assert (cat["folder_name"], cat["folder_missing"]) == ("Quillstream (Osprey)", False)
    assert os.path.normcase(cat["folder_path"]) == os.path.normcase(str(vendors / "Quillstream (Osprey)"))
    assert "Osprey" in cat["aliases"]
    assert categories.rescan_vendors(ctx) == {"added": [], "missing": [], "converted": [], "skipped": [],
                                              "restored": []}


def test_a_moved_vendors_root_keeps_every_vendor(ctx, vendors, tmp_path, store):
    (vendors / "Lumenfold").mkdir()
    (vendors / "Lumenfold (Fennick Software Supply)").mkdir()
    categories.rescan_vendors(ctx)
    before = {n: c["id"] for n, c in names(ctx).items()}
    moved = tmp_path / "moved" / "Vendors"
    moved.parent.mkdir()
    move_folder(vendors, moved)
    ctx.settings.set("vendors_root", str(moved))
    result = categories.rescan_vendors(ctx)
    assert result["added"] == [] and result["missing"] == [] and result["skipped"] == []
    assert sorted(result["restored"]) == ["Kestrelware", "Lumenfold", "Lumenfold (Fennick Software Supply)", "Mossgate", "Quillstream"]
    after = names(ctx)
    assert {n: c["id"] for n, c in after.items()} == before
    for cat in after.values():
        assert os.path.dirname(os.path.normcase(cat["folder_path"])) == os.path.normcase(str(moved))
        assert os.path.basename(cat["folder_path"]) == cat["folder_name"]


def test_remap_takes_a_renamed_folder_from_the_empty_category_rescan_made(ctx, vendors, store):
    categories.rescan_vendors(ctx)
    store.apply_ops(DAY, [up("a", "@Kestrelware population basis")], "w1")
    kestrelware = names(ctx)["Kestrelware"]
    move_folder(vendors / "Kestrelware", vendors / "Kestrelware Software")
    assert categories.rescan_vendors(ctx)["missing"] == ["Kestrelware"]
    dup = names(ctx)["Kestrelware Software"]
    categories.update_category(ctx, dup["id"], {"hidden": True, "sync_enabled": False})   # what a user may try
    cat = categories.remap_folder(ctx, kestrelware["id"], str(vendors / "Kestrelware Software"))
    assert (cat["id"], cat["folder_name"], cat["folder_missing"]) == (kestrelware["id"], "Kestrelware Software", False)
    assert "Kestrelware Software" not in names(ctx)
    assert categories.rescan_vendors(ctx)["added"] == []
    assert store.get_block("a")["categories"] == [{"id": kestrelware["id"], "inherited": False}]


def test_remap_never_takes_a_folder_from_a_category_with_content(ctx, vendors, store):
    categories.rescan_vendors(ctx)
    kestrelware = names(ctx)["Kestrelware"]
    move_folder(vendors / "Kestrelware", vendors / "Kestrelware Software")
    categories.rescan_vendors(ctx)
    store.apply_ops(DAY, [up("a", "@[Kestrelware Software] call")], "w1")      # now it has a note
    with pytest.raises(ValueError, match="already mapped"):
        categories.remap_folder(ctx, kestrelware["id"], str(vendors / "Kestrelware Software"))
    box = categories.create_category(ctx, "Tide", "vendor")                 # a vendor made by hand
    (vendors / "Tide").mkdir()
    assert categories.rescan_vendors(ctx)["converted"] == ["Tide"]
    with pytest.raises(ValueError, match="already mapped"):
        categories.remap_folder(ctx, kestrelware["id"], str(vendors / "Tide"))
    assert categories.get_category(ctx, box["id"])["folder_name"] == "Tide"
    assert "Kestrelware Software" in names(ctx)


def test_remap_accepts_a_path_copied_with_quotes(ctx, vendors):
    categories.rescan_vendors(ctx)
    topic = categories.create_category(ctx, "Tide")
    (vendors / "Tide Inc").mkdir()
    cat = categories.remap_folder(ctx, topic["id"], '  "' + str(vendors / "Tide Inc") + '" ')
    assert cat["folder_name"] == "Tide Inc"


def test_rescan_never_maps_a_folder_to_a_path_that_does_not_exist(ctx, vendors):
    os.mkdir(chr(92) * 2 + "?" + chr(92) + str(vendors / "Trailing."))    # only a long-path call can make it
    os.mkdir(chr(92) * 2 + "?" + chr(92) + str(vendors / "Trailing2 "))
    try:
        result = categories.rescan_vendors(ctx)
        for c in categories.list_categories(ctx):
            if c["folder_path"]:
                assert os.path.isdir(c["folder_path"]), c
        assert {s["folder"] for s in result["skipped"]} == {"Trailing.", "Trailing2 "}
    finally:
        for name in ("Trailing.", "Trailing2 "):
            os.rmdir(chr(92) * 2 + "?" + chr(92) + str(vendors / name))


def test_seed_topics_skip_collisions(ctx):
    categories.create_category(ctx, "helpdesk", "vendor")
    categories.create_category(ctx, "Expenses", aliases=["Receipts and purchasing card"])
    added = categories.seed_topics(ctx)
    assert added == ["Cloud suite rollout", "AI tools intake", "Tooling and trackers", "Team check-ins"]
    seeded = names(ctx)["Team check-ins"]
    assert (seeded["kind"], seeded["source"], seeded["folder_path"]) == ("topic", "seed", None)
    assert names(ctx)["helpdesk"]["kind"] == "vendor"
    assert categories.seed_topics(ctx) == []


def test_a_vendor_folder_wins_over_a_seeded_topic(ctx, vendors, store):
    categories.seed_topics(ctx)
    topic = names(ctx)["Helpdesk"]
    store.apply_ops(PAST, [up("a", "@Helpdesk intake form")], "w1")
    (vendors / "Helpdesk (Larkfield IT)").mkdir()
    result = categories.rescan_vendors(ctx)
    assert result["converted"] == ["Helpdesk"]
    assert "Helpdesk" not in result["added"]
    cat = categories.get_category(ctx, topic["id"])                      # same id
    assert (cat["kind"], cat["sync_enabled"], cat["folder_name"]) == ("vendor", True, "Helpdesk (Larkfield IT)")
    assert cat["aliases"] == ["Larkfield IT"] and cat["folder_missing"] is False
    assert store.get_block("a")["categories"] == [{"id": topic["id"], "inherited": False}]
    assert len([c for c in categories.list_categories(ctx) if c["name"].startswith("Helpdesk")]) == 1


def test_first_run_order_means_folders_win(ctx, vendors):
    (vendors / "Helpdesk").mkdir()
    result = categories.first_run(ctx)
    assert "Helpdesk" in result["rescan"]["added"]
    assert "Helpdesk" not in result["topics"]
    assert names(ctx)["Helpdesk"]["kind"] == "vendor"
    assert ctx.settings.get("seed_v1_done") is True
    assert categories.first_run(ctx) == {"skipped": True, "rescan": None, "topics": [], "aliases": []}


def test_alias_groups_add_only_when_exactly_one_category_matches(ctx, store):
    categories.rescan_vendors(ctx)                                       # Quillstream, Kestrelware, Mossgate (Talmere)
    for name in ["Feldspar", "Feldspar Vault", "Driftline", "Bellwether Stats"]:
        categories.create_category(ctx, name, "vendor")
    store.apply_ops(PAST, [up("a", "@Osprey renewal"), up("b", "@Bellwether license", None, 2.0)], "w1")
    added = categories.seed_aliases(ctx)
    assert sorted(added) == ["Bellwether", "Osprey"]
    cats = names(ctx)
    assert cats["Quillstream"]["aliases"] == ["Osprey"]
    assert cats["Bellwether Stats"]["aliases"] == ["Bellwether"]
    assert cats["Feldspar"]["aliases"] == [] and cats["Feldspar Vault"]["aliases"] == []     # two categories match
    assert cats["Driftline"]["aliases"] == []                                         # DriftLine is a case variant
    assert cats["Mossgate"]["aliases"] == ["Talmere"]
    assert store.get_block("a")["categories"] == [{"id": cats["Quillstream"]["id"], "inherited": False}]
    assert store.get_block("b")["categories"] == [{"id": cats["Bellwether Stats"]["id"], "inherited": False}]
    assert categories.seed_aliases(ctx) == []


def test_remap_folder(ctx, vendors, tmp_path):
    categories.rescan_vendors(ctx)
    topic = categories.create_category(ctx, "Tide")
    (vendors / "Tide Inc").mkdir()
    (vendors / "Kestrelware" / "Nested").mkdir()
    (tmp_path / "Outside").mkdir()
    cat = categories.remap_folder(ctx, topic["id"], str(vendors / "Tide Inc"))
    assert (cat["kind"], cat["folder_name"]) == ("vendor", "Tide Inc")
    assert cat["sync_enabled"] is True and cat["folder_missing"] is False
    with pytest.raises(ValueError):
        categories.remap_folder(ctx, topic["id"], str(vendors / "Kestrelware" / "Nested"))
    with pytest.raises(ValueError):
        categories.remap_folder(ctx, topic["id"], str(tmp_path / "Outside"))
    with pytest.raises(ValueError):
        categories.remap_folder(ctx, topic["id"], str(vendors / "Quillstream"))           # mapped to Quillstream
    with pytest.raises(ValueError):
        categories.remap_folder(ctx, topic["id"], str(vendors / "Nope"))
    with pytest.raises(LookupError):
        categories.remap_folder(ctx, 99999, str(vendors / "Tide Inc"))
    assert categories.rescan_vendors(ctx)["added"] == []                              # Tide Inc is mapped now


def test_sync_flag_and_pin_patch(ctx, changes):
    categories.rescan_vendors(ctx)
    val = names(ctx)["Quillstream"]
    changes.clear()
    off = categories.update_category(ctx, val["id"], {"sync_enabled": False, "ignored_key": 1})
    assert off["sync_enabled"] is False and off["name"] == "Quillstream"
    assert changes[-1].categories_meta is True and changes[-1].category_ids == {val["id"]}


@pytest.fixture
def mirror(ctx):
    return ctx.mirror


@pytest.fixture
def mroot(ctx) -> Path:
    return Path(ctx.settings.get("mirror_root"))


def test_kind_changes_from_topic_to_vendor_and_moves_the_library_file(ctx, mirror, mroot, changes):
    """A topic becomes a vendor with no folder (and syncs once it gets one, as a new vendor does). The change names
    the category, so its library file moves to Library\\Vendors and the old file says where it went. A vendor with
    no folder can go back to topic; any other kind is refused."""
    topic = categories.create_category(ctx, "Lowmoor")
    ctx.store.apply_ops(DAY, [up("a", "@Lowmoor quote came in at 3 percent")], "w1")
    assert mirror.write_category(topic["id"])["result"] == "created"
    changes.clear()
    vendor = categories.update_category(ctx, topic["id"], {"kind": "vendor"})
    assert (vendor["kind"], vendor["folder_path"], vendor["sync_enabled"]) == ("vendor", None, True)
    assert changes[-1].categories_meta is True and changes[-1].category_ids == {topic["id"]}
    assert mirror.write_category(topic["id"])["result"] == "created"
    assert (mroot / "Library" / "Vendors" / "Lowmoor.md").read_text(encoding="utf-8").startswith("# Lowmoor notes")
    old = (mroot / "Library" / "Topics" / "Lowmoor.md").read_text(encoding="utf-8")
    assert old.startswith("# Moved\n\nThis record is now Library\\Vendors\\Lowmoor.md."), old
    back = categories.update_category(ctx, topic["id"], {"kind": "topic"})
    assert (back["kind"], back["sync_enabled"]) == ("topic", False)
    for bad in ("planet", "", None, 5):
        with pytest.raises(ValueError, match="Kind must be vendor or topic"):
            categories.update_category(ctx, topic["id"], {"kind": bad})
    assert categories.get_category(ctx, topic["id"])["kind"] == "topic"


def test_an_exact_folder_name_wins_over_another_vendors_parenthetical_alias(ctx, vendors, store):
    """The real Vendors root has "Graniteview (Meridian)" (a reseller in the parenthetical) and "Meridian",
    and "Graniteview (Meridian)" is scanned first. Meridian still becomes a vendor of its own."""
    (vendors / "Graniteview (Meridian)").mkdir()
    (vendors / "Meridian").mkdir()
    result = categories.rescan_vendors(ctx)
    assert "Graniteview" in result["added"] and "Meridian" in result["added"]
    assert [s for s in result["skipped"] if s["folder"] == "Meridian"] == []
    cats = names(ctx)
    assert cats["Graniteview"]["aliases"] == [] and cats["Graniteview"]["folder_name"] == "Graniteview (Meridian)"
    assert (cats["Meridian"]["kind"], cats["Meridian"]["folder_name"]) == ("vendor", "Meridian")
    store.apply_ops(DAY, [up("a", "@Meridian sent the Graniteview quote")], "w1")
    assert store.get_block("a")["categories"] == [{"id": cats["Meridian"]["id"], "inherited": False}]


def test_a_new_folder_takes_its_name_back_from_a_parenthetical_alias(ctx, vendors, store, changes):
    (vendors / "Graniteview (Meridian)").mkdir()
    categories.rescan_vendors(ctx)
    graniteview = names(ctx)["Graniteview"]
    assert graniteview["aliases"] == ["Meridian"]
    store.apply_ops(PAST, [up("a", "@Meridian sent the Graniteview quote")], "w1")
    assert store.get_block("a")["categories"] == [{"id": graniteview["id"], "inherited": False}]
    (vendors / "Meridian").mkdir()
    changes.clear()
    result = categories.rescan_vendors(ctx)
    assert result["added"] == ["Meridian"] and result["skipped"] == []
    cats = names(ctx)
    assert cats["Graniteview"]["aliases"] == []
    # the earlier note was saved with the alias rewritten to the name, so it stays with Graniteview
    assert store.get_block("a")["body"] == "@Graniteview sent the Graniteview quote"
    assert store.get_block("a")["categories"] == [{"id": graniteview["id"], "inherited": False}]
    store.apply_ops(DAY, [up("b", "@Meridian quote for the renewal")], "w1")
    assert store.get_block("b")["body"] == "@Meridian quote for the renewal"
    assert store.get_block("b")["categories"] == [{"id": cats["Meridian"]["id"], "inherited": False}]
    assert any({graniteview["id"], cats["Meridian"]["id"]} <= set(c.category_ids) for c in changes)  # both refresh
    assert categories.rescan_vendors(ctx)["added"] == []                              # stable afterwards


def test_an_alias_the_user_typed_still_blocks_a_new_folder(ctx, vendors):
    acme = categories.create_category(ctx, "Acme", "vendor")
    categories.update_category(ctx, acme["id"], {"aliases": ["Meridian"]})
    (vendors / "Meridian").mkdir()
    result = categories.rescan_vendors(ctx)
    assert {"folder": "Meridian", "reason": "Name already used by Acme"} in result["skipped"]
    assert names(ctx)["Acme"]["aliases"] == ["Meridian"]


def test_a_vendor_whose_folder_is_gone_never_takes_a_folder_named_like_its_parenthetical(ctx, vendors, store,
                                                                                          tmp_path):
    """Graniteview's folder moved out of Vendors (archived), then a Meridian folder appears. Meridian is a
    vendor of its own; Graniteview stays Folder missing, and its notes never go into the Meridian folder."""
    (vendors / "Graniteview (Meridian)").mkdir()
    categories.rescan_vendors(ctx)
    graniteview = names(ctx)["Graniteview"]
    store.apply_ops(DAY, [up("a", "@Graniteview quote received for the renewal")], "w1")
    parked = tmp_path / "parked"
    parked.mkdir()
    move_folder(vendors / "Graniteview (Meridian)", parked / "Graniteview (Meridian)")
    assert categories.rescan_vendors(ctx)["missing"] == ["Graniteview"]
    (vendors / "Meridian").mkdir()
    result = categories.rescan_vendors(ctx)
    assert result == {"added": ["Meridian"], "missing": [], "converted": [], "skipped": [], "restored": []}
    cats = names(ctx)
    el, meridian = cats["Graniteview"], cats["Meridian"]
    assert (el["id"], el["folder_name"], el["folder_missing"], el["aliases"]) == (
        graniteview["id"], "Graniteview (Meridian)", True, [])
    assert os.path.normcase(el["folder_path"]) == os.path.normcase(str(vendors / "Graniteview (Meridian)"))
    assert (meridian["kind"], meridian["folder_name"], meridian["folder_missing"]) == ("vendor", "Meridian", False)
    assert ctx.sync.sync_one(el["id"])["status"] == "folder_missing"
    assert list((vendors / "Meridian").iterdir()) == []                  # nothing written into Meridian's folder
    assert list((parked / "Graniteview (Meridian)").iterdir()) == []
    store.apply_ops(DAY, [up("b", "@Meridian sent the quote", None, 2.0)], "w1")
    assert store.get_block("b")["body"] == "@Meridian sent the quote"
    assert store.get_block("b")["categories"] == [{"id": meridian["id"], "inherited": False}]
    assert store.get_block("a")["categories"] == [{"id": el["id"], "inherited": False}]
    move_folder(parked / "Graniteview (Meridian)", vendors / "Graniteview (Meridian)")      # brought back later
    assert categories.rescan_vendors(ctx)["restored"] == ["Graniteview"]
    assert categories.get_category(ctx, el["id"])["folder_missing"] is False


def test_seeded_and_typed_aliases_still_find_a_renamed_folder(ctx, vendors):
    """Only an alias that is the parenthetical of the vendor's own folder name never claims a folder."""
    (vendors / "Feldspar").mkdir()
    (vendors / "Acme").mkdir()
    categories.first_run(ctx)                                                  # seeds Feldspar Legal, Feldspar Vault
    feldspar, acme = names(ctx)["Feldspar"], names(ctx)["Acme"]
    assert feldspar["aliases"] == ["Feldspar Legal", "Feldspar Vault"]
    categories.update_category(ctx, acme["id"], {"aliases": ["Roadrunner"]})   # typed in Settings
    move_folder(vendors / "Feldspar", vendors / "Feldspar Vault")
    move_folder(vendors / "Acme", vendors / "Roadrunner (Acme Corp)")
    result = categories.rescan_vendors(ctx)
    assert sorted(result["restored"]) == ["Acme", "Feldspar"]
    assert result["added"] == [] and result["missing"] == [] and result["skipped"] == []
    cats = names(ctx)
    assert (cats["Feldspar"]["id"], cats["Feldspar"]["folder_name"]) == (feldspar["id"], "Feldspar Vault")
    assert (cats["Acme"]["id"], cats["Acme"]["folder_name"]) == (acme["id"], "Roadrunner (Acme Corp)")
    assert cats["Acme"]["aliases"] == ["Roadrunner", "Acme Corp"]
    assert "Feldspar Vault" not in cats and "Roadrunner" not in cats


def copy_root(vendors: Path, moved: Path) -> Path:
    """A moved Vendors root: the same folder names, made empty (renaming the real one can hit a
    file still open in another process on Windows)."""
    for p in vendors.iterdir():
        if p.is_dir():
            (moved / p.name).mkdir(parents=True)
    return moved


@pytest.mark.parametrize("vendor", ["Graniteview", "Zeta"])          # sorts before and after "Meridian"
def test_a_moved_root_with_a_new_folder_named_like_a_parenthetical(ctx, vendors, tmp_path, store, vendor):
    """The Vendors root moved, and the new root also has a new folder named exactly like a vendor's
    parenthetical alias. The vendor takes back its own folder and the new folder becomes a vendor of
    its own, whichever name sorts first."""
    folder = f"{vendor} (Meridian)"
    (vendors / folder).mkdir()
    categories.rescan_vendors(ctx)
    before = names(ctx)[vendor]
    assert before["aliases"] == ["Meridian"]
    store.apply_ops(DAY, [up("a", f"@{vendor} renewal quote")], "w1")
    moved = copy_root(vendors, tmp_path / "moved" / "Vendors")
    (moved / "Meridian").mkdir()
    ctx.settings.set("vendors_root", str(moved))
    result = categories.rescan_vendors(ctx)
    assert result["added"] == ["Meridian"] and result["missing"] == [] and result["skipped"] == []
    assert sorted(result["restored"]) == sorted(["Kestrelware", "Mossgate", "Quillstream", vendor])
    cats = names(ctx)
    cat = cats[vendor]
    assert (cat["id"], cat["folder_name"], cat["folder_missing"], cat["aliases"]) == (before["id"], folder, False, [])
    assert os.path.normcase(cat["folder_path"]) == os.path.normcase(str(moved / folder))
    assert cats["Meridian"]["folder_name"] == "Meridian" and folder not in cats
    assert ctx.sync.sync_one(cat["id"])["status"] == "ok"
    assert (moved / folder / f"{vendor}_Notes.md").is_file() and list((moved / "Meridian").iterdir()) == []


def test_a_moved_root_gives_each_vendor_the_folder_with_its_own_folder_name_first(ctx, vendors, tmp_path, store):
    """Zeta's folder is "Zeta (Omega)". The Vendors root moves, and the new root also has a new folder
    "Zeta". The vendor takes back the folder with its own folder name, even though "Zeta" sorts first
    and carries its name; the new folder cannot take the name."""
    (vendors / "Zeta (Omega)").mkdir()
    categories.rescan_vendors(ctx)
    zeta = names(ctx)["Zeta"]
    assert (zeta["folder_name"], zeta["aliases"]) == ("Zeta (Omega)", ["Omega"])
    store.apply_ops(DAY, [up("a", "@Zeta renewal")], "w1")
    moved = copy_root(vendors, tmp_path / "moved" / "Vendors")
    (moved / "Zeta").mkdir()
    ctx.settings.set("vendors_root", str(moved))
    result = categories.rescan_vendors(ctx)
    assert result["added"] == [] and result["missing"] == []
    assert result["skipped"] == [{"folder": "Zeta", "reason": "Name already used by Zeta"}]
    assert sorted(result["restored"]) == ["Kestrelware", "Mossgate", "Quillstream", "Zeta"]
    cat = categories.get_category(ctx, zeta["id"])
    assert (cat["folder_name"], cat["folder_missing"]) == ("Zeta (Omega)", False)
    assert os.path.normcase(cat["folder_path"]) == os.path.normcase(str(moved / "Zeta (Omega)"))
    assert sorted(names(ctx)) == ["Kestrelware", "Mossgate", "Quillstream", "Zeta"]


@pytest.mark.parametrize("vendor", ["Graniteview", "Zeta"])          # sorts before and after "Meridian"
def test_a_renamed_folder_counts_before_a_new_folder_in_the_same_rescan(ctx, vendors, vendor):
    """"<vendor> (Meridian)" is renamed to "<vendor>" and a "Meridian" folder is added before the next
    rescan. The rename is applied first, so the alias no longer comes from the vendor's folder name
    and stays with it: the same result as two separate rescans, whichever name sorts first."""
    (vendors / f"{vendor} (Meridian)").mkdir()
    categories.rescan_vendors(ctx)
    before = names(ctx)[vendor]
    move_folder(vendors / f"{vendor} (Meridian)", vendors / vendor)
    (vendors / "Meridian").mkdir()
    result = categories.rescan_vendors(ctx)
    assert result["restored"] == [vendor] and result["added"] == []
    assert result["skipped"] == [{"folder": "Meridian", "reason": f"Name already used by {vendor}"}]
    cat = names(ctx)[vendor]
    assert (cat["id"], cat["folder_name"], cat["aliases"]) == (before["id"], vendor, ["Meridian"])
    assert "Meridian" not in names(ctx)


def test_people_the_seed_linked_through_a_taken_alias_move_to_the_new_vendor(ctx, vendors, changes):
    """Contacts filed under "Meridian" were linked to Graniteview through its parenthetical alias. When a
    Meridian folder takes the alias, seeded links follow it; links a person set by hand stay."""
    from daybook import people
    from tests import builders
    contact = ["Meridian", "", "Account manager", "", "Vendor", "2026-10-01", "Meridian quote.msg"]
    builders.make_matrix(Path(ctx.settings.get("matrix_path")), [], [
        [contact[0], "Pat Rep", *contact[2:]],
        [contact[0], "Kim Hand", *contact[2:]],
        ["meridian", "Ray Case", *contact[2:]],
        ["Graniteview", "Eli Stack", *contact[2:]],
    ])
    (vendors / "Graniteview (Meridian)").mkdir()
    categories.rescan_vendors(ctx)
    people.seed(ctx)
    el = names(ctx)["Graniteview"]
    by = {p["name"]: p for p in people.list_people(ctx)}
    assert {n: by[n]["vendor_category_id"] for n in ("Pat Rep", "Kim Hand", "Ray Case", "Eli Stack")} == {
        n: el["id"] for n in ("Pat Rep", "Kim Hand", "Ray Case", "Eli Stack")}
    people.update_person(ctx, by["Kim Hand"]["id"], {"vendor_category_id": None})        # edited by hand,
    people.update_person(ctx, by["Kim Hand"]["id"], {"vendor_category_id": el["id"]})    # so it is locked
    lee = people.create_person(ctx, {"name": "Lee Added", "org": "Meridian", "vendor_category_id": el["id"]})
    (vendors / "Meridian").mkdir()
    changes.clear()
    categories.rescan_vendors(ctx)
    meridian = names(ctx)["Meridian"]
    by = {p["name"]: p for p in people.list_people(ctx)}
    assert by["Pat Rep"]["vendor_category_id"] == meridian["id"]
    assert by["Ray Case"]["vendor_category_id"] == meridian["id"]                 # org compared case-insensitively
    assert by["Pat Rep"]["locked_fields"] == []                                   # not a hand edit
    assert by["Kim Hand"]["vendor_category_id"] == el["id"]                       # set by hand
    assert by["Lee Added"]["vendor_category_id"] == el["id"] and lee["source"] == "manual"   # added by hand
    assert by["Eli Stack"]["vendor_category_id"] == el["id"]                      # filed under Graniteview
    assert any(c.people for c in changes)
    people.seed(ctx)                                                              # Reload people from files keeps it
    assert people.find_by_name(ctx, "Pat Rep")["vendor_category_id"] == meridian["id"]


def test_remap_takes_back_a_folder_renamed_to_its_parenthetical_after_the_seed_links_moved(ctx, vendors, changes):
    """The user renames "Graniteview (Meridian)" to "Meridian". The rescan makes Meridian a vendor of its own and
    moves the contacts the seed linked through the alias to it (section 6, step 3), so Remap is how Graniteview
    gets its folder back. Links the seed made are not content: Remap still drops the new category, and those
    people follow the folder back to Graniteview instead of losing their link. A person linked by hand still
    blocks Remap, as any other content does."""
    from daybook import people
    from tests import builders
    contact = ["Meridian", "", "Account manager", "", "Vendor", "2026-10-01", "Meridian quote.msg"]
    builders.make_matrix(Path(ctx.settings.get("matrix_path")), [], [
        [contact[0], "Pat Rep", *contact[2:]],
        [contact[0], "Ray Case", *contact[2:]],
    ])
    (vendors / "Graniteview (Meridian)").mkdir()
    categories.rescan_vendors(ctx)
    people.seed(ctx)
    el = names(ctx)["Graniteview"]
    move_folder(vendors / "Graniteview (Meridian)", vendors / "Meridian")              # renamed by the user
    result = categories.rescan_vendors(ctx)
    assert (result["added"], result["missing"]) == (["Meridian"], ["Graniteview"])
    meridian = names(ctx)["Meridian"]
    assert {people.find_by_name(ctx, n)["vendor_category_id"] for n in ("Pat Rep", "Ray Case")} == {meridian["id"]}
    lee = people.create_person(ctx, {"name": "Lee Added", "org": "Meridian", "vendor_category_id": meridian["id"]})
    with pytest.raises(ValueError, match="already mapped to Meridian"):              # a link set by hand is content
        categories.remap_folder(ctx, el["id"], str(vendors / "Meridian"))
    people.update_person(ctx, lee["id"], {"vendor_category_id": None})
    changes.clear()
    cat = categories.remap_folder(ctx, el["id"], str(vendors / "Meridian"))
    assert (cat["id"], cat["folder_name"], cat["folder_missing"]) == (el["id"], "Meridian", False)
    assert "Meridian" not in names(ctx)                                             # the empty category is dropped
    assert {people.find_by_name(ctx, n)["vendor_category_id"] for n in ("Pat Rep", "Ray Case")} == {el["id"]}
    assert people.find_by_name(ctx, "Pat Rep")["locked_fields"] == []               # still the seed's link
    assert people.find_by_name(ctx, "Lee Added")["vendor_category_id"] is None
    assert any(c.people for c in changes)
    assert categories.rescan_vendors(ctx)["added"] == []
    assert ctx.sync.sync_one(el["id"])["status"] != "folder_missing"


def test_a_typed_alias_is_taken_once_it_is_the_parenthetical_of_its_vendors_folder_name(ctx, vendors):
    """Where an alias came from is not stored. It is taken exactly while it equals the parenthetical
    of its vendor's current folder name, whoever typed it (CONTRACTS section 6)."""
    (vendors / "Graniteview").mkdir()
    categories.rescan_vendors(ctx)
    el = names(ctx)["Graniteview"]
    categories.update_category(ctx, el["id"], {"aliases": ["Meridian"]})          # typed in Settings
    (vendors / "Meridian").mkdir()
    result = categories.rescan_vendors(ctx)
    assert result["skipped"] == [{"folder": "Meridian", "reason": "Name already used by Graniteview"}]
    move_folder(vendors / "Graniteview", vendors / "Graniteview (Meridian)")               # now also the parenthetical
    result = categories.rescan_vendors(ctx)
    assert (result["restored"], result["added"], result["skipped"]) == (["Graniteview"], ["Meridian"], [])
    cats = names(ctx)
    assert (cats["Graniteview"]["id"], cats["Graniteview"]["folder_name"], cats["Graniteview"]["aliases"]) == (
        el["id"], "Graniteview (Meridian)", [])
    assert cats["Meridian"]["folder_name"] == "Meridian"


def test_a_parenthetical_alias_is_kept_once_the_folder_name_no_longer_has_it(ctx, vendors):
    (vendors / "Graniteview (Meridian)").mkdir()
    categories.rescan_vendors(ctx)
    el = names(ctx)["Graniteview"]
    move_folder(vendors / "Graniteview (Meridian)", vendors / "Graniteview")
    assert categories.rescan_vendors(ctx)["restored"] == ["Graniteview"]
    (vendors / "Meridian").mkdir()
    result = categories.rescan_vendors(ctx)
    assert result["skipped"] == [{"folder": "Meridian", "reason": "Name already used by Graniteview"}]
    assert names(ctx)["Graniteview"]["aliases"] == ["Meridian"]                        # just an alias now
    categories.update_category(ctx, el["id"], {"aliases": []})                     # removed in Settings
    assert categories.rescan_vendors(ctx)["added"] == ["Meridian"]
