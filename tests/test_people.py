"""People: seed sources, dedupe, locked edits, renames, person page (SPEC 10, CONTRACTS 7)."""
from __future__ import annotations

import hashlib
import os
from datetime import datetime
from pathlib import Path

import pytest

from daybook import categories, people, search
from daybook.text import has_forbidden_dash, name_key
from tests import builders

DAY = "2026-11-03"          # the clock fixture's today
EM = chr(0x2014)


def up(bid, body, parent=None, pos=1.0, base=None, **fields):
    block = {"id": bid, "parent_id": parent, "position": pos, "body": body, "private": False,
             "collapsed": False, "task_ref": None, "conflict_of": None}
    block.update(fields)
    return {"op": "upsert", "base": base, "block": block}


def delete(store, bid):
    b = store.get_block(bid)
    store.apply_ops(b["day"], [{"op": "delete", "id": bid, "base": b["updated_at"]}], "w1")


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def matrix_path(ctx) -> Path:
    return Path(ctx.settings.get("matrix_path"))


def seed_path(ctx) -> Path:
    return Path(ctx.settings.get("people_seed_path"))


@pytest.fixture
def vendors(ctx):
    """Map the fake vendor folders (Quillstream, Kestrelware, Mossgate (Talmere)); name -> category id."""
    categories.rescan_vendors(ctx)
    return {c["name"]: c["id"] for c in categories.list_categories(ctx)}


@pytest.fixture
def changes(ctx):
    got = []
    ctx.events.subscribe(got.append)
    return got


# ---------------------------------------------------------------------------
# Source 1: the section 4 table of the core md
# ---------------------------------------------------------------------------

def test_core_table_rows_become_people():
    rows = people.parse_people_table(builders.CORE_MD)
    assert [r["name"] for r in rows] == ["Priyanka Raman", "Amara Diallo", "Marcus Oyelaran", "Ingrid Solheim",
                                         "Tomas Reyes", "Elena Brandt", "Rosa Mendel"]
    assert all(r["side"] == "Internal" and r["source"] == "core_md" for r in rows)
    assert all(r["org"] is None and r["email"] is None and r["vendor_category_id"] is None for r in rows)
    raman, amara, greg = rows[:3]
    # single-name rows: role is the text before the first ';', notes the whole cell
    assert raman["role"] == "Senior Sourcing Manager, Procurement"
    assert raman["notes"] == "Senior Sourcing Manager, Procurement; signatory on most SAM instruments"
    assert (amara["role"], amara["notes"]) == ("Director, IT Operations", "Director, IT Operations; Dana's manager")
    assert greg["role"] == "Email platform"
    # multi-name rows split on ',' and ';': role blank, the row text in notes
    for r in rows[3:5]:
        assert r["role"] is None and r["notes"] == "Ingrid Solheim, Tomas Reyes: Procurement buyers and request owners"
    for r in rows[5:]:
        assert r["role"] is None
        assert r["notes"] == "Elena Brandt; Rosa Mendel: Privacy review; Legal AI and Data Services"


def test_only_the_first_table_under_section_4_is_read():
    md = "\n".join([
        "# Transfer", "",
        "## 3. Other people", "", "| Person | Role |", "|---|---|", "| Not Me | Elsewhere |", "",
        "## 4. Internal people", "", "Intro text with a | pipe.", "",
        "Person | Role and relevance", ":--- | ---:",
        f"**Ann Lee** | Buyer {EM} Procurement; owns POs",
        "[Bo Chen](mailto:bo.chen@example.com) | `AP` lead",
        "*Cy Dee* |",
        "", "| Second | Table |", "|---|---|", "| Dee Two | Ignored |", "",
        "## 5. Next", "", "| Person | Role |", "|---|---|", "| Ed Five | Not section 4 |"])
    rows = people.parse_people_table(md)
    assert [r["name"] for r in rows] == ["Ann Lee", "Bo Chen", "Cy Dee"]
    assert rows[0]["role"] == "Buyer, Procurement"              # em dash scrubbed
    assert rows[0]["notes"] == "Buyer, Procurement; owns POs"
    assert rows[1]["role"] == "AP lead"
    assert rows[2]["role"] is None and rows[2]["notes"] is None
    # "## 4" without its dot is no section 4 heading, so the file is read from its first table
    no_dot = people.parse_people_table("# Notes\n\n## 4 No dot, no section\n| A | B |\n|---|---|\n| X | Y |\n")
    assert [r["name"] for r in no_dot] == ["X"]
    # with the heading, only section 4 counts: a table in another section is not read
    elsewhere = "## 4. People\n\nNo table yet.\n\n## 5. Other\n\n| A | B |\n|---|---|\n| Z | W |\n"
    assert people.parse_people_table(elsewhere) == []
    assert people.parse_people_table("") == []


def test_a_people_file_without_section_4_reads_its_first_table():
    rows = people.parse_people_table("| Name | Role |\n|---|---|\n| Pat Lee | Buyer |\n")
    assert [p["name"] for p in rows] == ["Pat Lee"]


# ---------------------------------------------------------------------------
# Source 2: the matrix Contacts sheet
# ---------------------------------------------------------------------------

def test_contacts_come_from_the_matrix_and_link_to_vendors(ctx, vendors):
    found = {r["name"]: r for r in people.read_contacts(ctx)}
    assert set(found) == {"Caleb Nwosu", "Hannah Lindqvist", "Bram de Vries", "Marcus Oyelaran", "Corvane orders and billing"}
    caleb = found["Caleb Nwosu"]
    assert caleb["vendor_category_id"] == vendors["Quillstream"]
    assert (caleb["org"], caleb["side"], caleb["email"]) == ("Quillstream", "Vendor", "caleb.nwosu@quillstream.example")
    assert caleb["role"] == "Account Manager, issued the three renewal quotes"
    assert caleb["notes"] == "Seen Aug 19, 2026 in Re Fw Larkfield Quillstream Renewal.eml"
    assert caleb["source"] == "matrix_contacts"
    assert found["Bram de Vries"]["vendor_category_id"] == vendors["Kestrelware"]
    ed = found["Corvane orders and billing"]                           # one mailbox, not split on "and"
    assert (ed["side"], ed["org"], ed["vendor_category_id"]) == ("Reseller", "Mossgate", vendors["Mossgate"])
    greg = found["Marcus Oyelaran"]                    # the sheet's older name for the internal side: no vendor as org
    assert (greg["side"], greg["org"], greg["vendor_category_id"]) == ("Internal", None, vendors["Quillstream"])


def test_contact_rows_split_only_when_they_clearly_list_people(ctx, vendors):
    rows = [
        ["Quillstream", "Ann Lee; Bo Chen", "Account team", "ann@quillstream.example; bo@quillstream.example", "Vendor",
         datetime(2026, 10, 30), "thread.eml"],
        ["Kestrelware", "Kestrelware support desk;", "Support mailbox", "support@kestrelware.example", "vendor", None, None],
        ["Kestrelware", "Cy Dee; Eve Fox", None, "team@kestrelware.example", "Partner", "sometime", None],
        ["Unknown Co", "  ", "nobody", None, None, None, None],
    ]
    builders.make_matrix(matrix_path(ctx), [], rows)
    found = {r["name"]: r for r in people.read_contacts(ctx)}
    assert set(found) == {"Ann Lee", "Bo Chen", "Kestrelware support desk", "Cy Dee", "Eve Fox"}
    ann, bo = found["Ann Lee"], found["Bo Chen"]
    assert ann["role"] is None and bo["role"] is None
    assert (ann["email"], bo["email"]) == ("ann@quillstream.example", "bo@quillstream.example")
    assert ann["notes"] == bo["notes"] == ("Ann Lee; Bo Chen: Account team, ann@quillstream.example; bo@quillstream.example."
                                           " Seen Oct 30, 2026 in thread.eml")
    assert (ann["org"], ann["vendor_category_id"]) == ("Quillstream", vendors["Quillstream"])
    desk = found["Kestrelware support desk"]
    assert (desk["side"], desk["role"], desk["email"], desk["notes"]) == (
        "Vendor", "Support mailbox", "support@kestrelware.example", None)
    cy = found["Cy Dee"]                     # one shared address for two people: kept in notes only
    assert cy["email"] is None and cy["side"] is None
    assert cy["notes"] == "Cy Dee; Eve Fox: team@kestrelware.example. Seen sometime"


def test_seed_reads_a_copy_and_leaves_the_sources_untouched(ctx, monkeypatch):
    import openpyxl
    sources = [matrix_path(ctx), seed_path(ctx)]
    before = {p: (sha(p), os.stat(p).st_mtime_ns) for p in sources}
    opened = []
    real_load = openpyxl.load_workbook

    def spy(filename, *args, **kwargs):
        opened.append((Path(getattr(filename, "name", filename)), kwargs.get("read_only"), kwargs.get("data_only")))
        return real_load(filename, *args, **kwargs)

    monkeypatch.setattr(openpyxl, "load_workbook", spy)
    res = people.seed(ctx)
    assert res["warnings"] == [] and res["added"] == 11
    tmp = ctx.profile.tmp_dir.resolve()
    assert len(opened) == 1
    copy, read_only, data_only = opened[0]
    assert tmp in copy.resolve().parents and read_only is True and data_only is True
    assert {p: (sha(p), os.stat(p).st_mtime_ns) for p in sources} == before
    assert list(ctx.profile.tmp_dir.iterdir()) == []


# ---------------------------------------------------------------------------
# Seeding, dedupe, locks
# ---------------------------------------------------------------------------

def test_first_seed_adds_both_sources_and_dedupes_a_person_in_both(ctx, store, vendors, changes):
    store.apply_ops(DAY, [up("t", "[ ] pull Finance counts wait:[Bram de Vries]")], "w1")
    assert store.get_block("t")["task"]["waiting_on"] is None
    res = people.seed(ctx)
    assert res == {"added": 11, "updated": 1, "skipped": 0, "warnings": [], "sources_read": 2}
    everyone = {p["name"]: p for p in people.list_people(ctx)}
    assert len(everyone) == 11
    assert [n for n in everyone if name_key(n) == "marcus oyelaran"] == ["Marcus Oyelaran"]
    greg = everyone["Marcus Oyelaran"]
    # the core md record is kept; the matrix fills its empty fields
    assert (greg["role"], greg["side"], greg["source"]) == ("Email platform", "Internal", "core_md")
    assert greg["notes"] == "Email platform; Quillstream deciding stakeholder; Cinderpath sizing"
    assert greg["email"] == "marcus.oyelaran@larkfield.example" and greg["vendor_category_id"] == vendors["Quillstream"]
    assert greg["org"] is None and greg["locked_fields"] == []
    assert everyone["Caleb Nwosu"]["source"] == "matrix_contacts"
    assert store.get_block("t")["task"]["waiting_on"] == everyone["Bram de Vries"]["id"]   # tasks relink
    assert [p["name"] for p in search.search(ctx, "account manager")["people"]] == ["Caleb Nwosu"]
    assert any(c.people for c in changes)
    # a second run finds nothing new and deletes nobody
    assert people.seed(ctx) == {"added": 0, "updated": 0, "skipped": 12, "warnings": [], "sources_read": 2}
    assert len(people.list_people(ctx)) == 11


def test_existing_people_only_get_their_empty_fields_filled(ctx, vendors):
    mel = people.create_person(ctx, {"name": "hannah lindqvist", "role": "CSM"}, source="inline")
    res = people.seed(ctx)
    assert (res["added"], res["updated"], res["skipped"]) == (10, 2, 0)
    after = people.get_person(ctx, mel["id"])
    assert (after["name"], after["role"], after["source"]) == ("hannah lindqvist", "CSM", "inline")
    assert after["email"] == "hannah.lindqvist@quillstream.example" and after["vendor_category_id"] == vendors["Quillstream"]
    assert (after["org"], after["side"]) == ("Quillstream", "Vendor")
    assert after["notes"] == "Seen Aug 12, 2026 in Re Fw Larkfield Quillstream Renewal.eml"


def test_manual_edits_are_locked_and_never_overwritten_by_a_refresh(ctx, vendors):
    people.seed(ctx)
    caleb = people.find_by_name(ctx, "CALEB NWOSU")
    edited = people.update_person(ctx, caleb["id"], {
        "role": "Renewals rep", "email": "  ", "org": "Quillstream", "side": "vendor", "id": 999, "source": "x"})
    assert edited["role"] == "Renewals rep" and edited["email"] is None
    assert (edited["org"], edited["side"], edited["source"]) == ("Quillstream", "Vendor", "matrix_contacts")
    assert sorted(edited["locked_fields"]) == ["email", "role"]    # values that did not change are not locked
    res = people.seed(ctx)
    assert (res["added"], res["updated"]) == (0, 0)
    assert people.get_person(ctx, caleb["id"]) == edited            # the cleared email stays empty
    unlinked = people.update_person(ctx, caleb["id"], {"vendor_category_id": None})
    assert unlinked["vendor_category_id"] is None
    people.seed(ctx)
    assert people.get_person(ctx, caleb["id"])["vendor_category_id"] is None


def test_a_refresh_does_not_add_back_a_renamed_seed_person(ctx):
    people.seed(ctx)
    raman = people.find_by_name(ctx, "Priyanka Raman")
    people.update_person(ctx, raman["id"], {"name": "Priya Raman", "email": "priya.raman@larkfield.example"})
    res = people.seed(ctx)
    assert (res["added"], res["updated"]) == (0, 0)
    names = [p["name"] for p in people.list_people(ctx)]
    assert "Priyanka Raman" not in names and "Priya Raman" in names and len(names) == 11
    # renaming back drops the remembered name; a refresh still finds the person by name
    people.update_person(ctx, raman["id"], {"name": "Priyanka Raman"})
    assert people.seed(ctx)["added"] == 0 and len(people.list_people(ctx)) == 11
    assert ctx.settings.get(people.FORMER_NAMES) == {"priya raman": raman["id"]}


def test_missing_seed_file_warns_and_contacts_still_load(ctx, vendors):
    seed_path(ctx).unlink()
    res = people.seed(ctx)
    assert res["warnings"] == ["People file not found: People_File_TEST.md. Check it in Settings, Paths."]
    assert (res["added"], res["updated"]) == (5, 0)
    greg = people.find_by_name(ctx, "marcus oyelaran")
    assert (greg["source"], greg["role"]) == ("matrix_contacts", "Quillstream deciding stakeholder")
    seed_path(ctx).write_text("# Notes\n\n## 4. People\n\nNo table yet.\n", encoding="utf-8")
    res = people.seed(ctx)
    assert res["warnings"] == ["No people table found in People_File_TEST.md. The app reads a Markdown "
                               "table with a Name column."]


def test_a_missing_people_file_names_the_setting(ctx, tmp_path):
    ctx.settings.set("people_seed_path", str(tmp_path / "gone.md"))
    assert people.seed(ctx)["warnings"] == ["People file not found: gone.md. Check it in Settings, Paths."]


def test_a_people_file_with_one_table_and_no_heading_seeds_people(ctx, tmp_path):
    """A user's own people file: one table, no "## 4." heading ("a Markdown table with a Name
    column"); a file with no table at all names what the app reads."""
    mine = tmp_path / "people.md"
    mine.write_text("# Our team\n\n| Name | Role |\n|---|---|\n| Pat Lee | Buyer |\n", encoding="utf-8")
    ctx.settings.set("people_seed_path", str(mine))
    res = people.seed(ctx)
    assert res["warnings"] == [] and people.find_by_name(ctx, "Pat Lee")["role"] == "Buyer"
    mine.write_text("# Our team\n\nNo table yet.\n", encoding="utf-8")
    assert people.seed(ctx)["warnings"] == [
        "No people table found in people.md. The app reads a Markdown table with a Name column."]


def test_unreadable_matrix_warns_and_the_internal_people_still_load(ctx):
    matrix_path(ctx).write_bytes(b"this is not a workbook")
    res = people.seed(ctx)
    assert (res["added"], res["updated"]) == (7, 0)
    assert res["warnings"] == ["Could not read the Contacts sheet of the contract matrix:"
                               " the file could not be opened as a workbook."]
    assert {p["source"] for p in people.list_people(ctx)} == {"core_md"}
    assert list(ctx.profile.tmp_dir.iterdir()) == []


def test_matrix_without_contacts_or_missing_warns(ctx):
    import openpyxl
    wb = openpyxl.Workbook()
    wb.active.title = "Deadlines"
    wb.save(matrix_path(ctx))
    wb.close()
    res = people.seed(ctx)
    assert res["added"] == 7
    assert res["warnings"] == ["Could not read the Contacts sheet of the contract matrix: sheet Contacts not found."]
    matrix_path(ctx).unlink()
    seed_path(ctx).unlink()
    res = people.seed(ctx)
    assert res == {"added": 0, "updated": 0, "skipped": 0, "sources_read": 0, "warnings": [
        "People file not found: People_File_TEST.md. Check it in Settings, Paths.",
        "Contract matrix file not found: Contract_Matrix_TEST.xlsx."]}
    assert list(ctx.profile.tmp_dir.iterdir()) == []


def test_seed_file_in_a_windows_code_page_still_reads(ctx):
    curly = "Dana" + chr(0x2019) + "s manager"        # byte 0x92 in cp1252, invalid as UTF-8
    seed_path(ctx).write_bytes(builders.CORE_MD.replace("Dana's manager", curly).encode("cp1252"))
    people.seed(ctx)
    assert people.find_by_name(ctx, "Amara Diallo")["notes"] == "Director, IT Operations; " + curly


def test_seeded_text_never_holds_em_dashes(ctx, clock):
    md = builders.CORE_MD.replace("Director, IT Operations", f"Director {EM} IT Operations")
    seed_path(ctx).write_text(md, encoding="utf-8")
    contacts = builders.default_contact_rows(clock.today)
    contacts[1][2] = f"Senior Customer Success Manager {EM} renewals"
    builders.make_matrix(matrix_path(ctx), builders.default_deadline_rows(clock.today), contacts)
    people.seed(ctx)
    assert people.find_by_name(ctx, "Amara Diallo")["role"] == "Director, IT Operations"
    assert people.find_by_name(ctx, "Hannah Lindqvist")["role"] == "Senior Customer Success Manager, renewals"
    for person in people.list_people(ctx):
        assert not any(has_forbidden_dash(str(v)) for v in person.values())


# ---------------------------------------------------------------------------
# The internal side: stored as Internal, shown as the organization named in Settings
# ---------------------------------------------------------------------------

def put_side(ctx, pid, side) -> None:
    """Store a side as it is, as a row under the other word for the internal side is stored."""
    with ctx.db.tx() as conn:
        conn.execute("UPDATE people SET side=? WHERE id=?", (side, pid))


def stored_side(ctx, pid):
    return ctx.db.one("SELECT side FROM people WHERE id=?", (pid,))["side"]


def test_the_internal_side_is_stored_as_internal_and_labeled_by_the_organization(ctx):
    assert people.INTERNAL == "Internal" and people.SIDES == ("Internal", "Vendor", "Reseller")
    assert people.side_label("") == people.side_label(None) == people.side_label("  ") == "Internal"
    assert people.side_label("  Acme   Health ") == "Acme Health"
    pat = people.create_person(ctx, {"name": "Pat Lee", "side": "INTERNAL"})
    assert pat["side"] == "Internal" and stored_side(ctx, pat["id"]) == "Internal"
    bo = people.create_person(ctx, {"name": "Bo Chen", "side": " reseller "})
    assert bo["side"] == "Reseller" and stored_side(ctx, bo["id"]) == "Reseller"


def test_the_organization_and_the_other_word_also_mean_the_internal_side(ctx):
    ctx.settings.set("organization_name", "Acme Health")
    for i, typed in enumerate(("acme health", "  ACME   Health ", "Internal", "customer")):
        person = people.create_person(ctx, {"name": f"Person {i}", "side": typed})
        assert person["side"] == "Internal" and stored_side(ctx, person["id"]) == "Internal", typed


def test_a_side_that_is_none_of_the_three_names_the_organization(ctx):
    with pytest.raises(ValueError) as refused:
        people.create_person(ctx, {"name": "Bo", "side": "Partner"})
    assert str(refused.value) == "Side must be Internal, Vendor, or Reseller."
    ctx.settings.set("organization_name", "Acme Health")
    with pytest.raises(ValueError) as refused:
        people.create_person(ctx, {"name": "Bo", "side": "Partner"})
    assert str(refused.value) == "Side must be Acme Health, Vendor, or Reseller."
    pat = people.create_person(ctx, {"name": "Pat Lee"})
    with pytest.raises(ValueError, match="^Side must be Acme Health, Vendor, or Reseller.$"):
        people.update_person(ctx, pat["id"], {"side": "Partner"})


def test_a_row_stored_with_the_other_internal_word_keeps_working_and_is_never_rewritten(ctx, client):
    """A database may hold people stored with the side "Customer" (people.INTERNAL_ALIAS). Every answer gives them the
    internal side; an edit of another field, or a save of the side they already have, leaves the stored row as it
    is; only a real change of side writes it, the new way."""
    pat = people.create_person(ctx, {"name": "Pat Lee", "side": "Vendor"})
    put_side(ctx, pat["id"], "Customer")
    assert people.get_person(ctx, pat["id"])["side"] == "Internal"
    assert [p["side"] for p in people.list_people(ctx) if p["id"] == pat["id"]] == ["Internal"]
    assert [p["side"] for p in search.search(ctx, "Pat Lee")["people"]] == ["Internal"]
    answers = (client.get("/api/people").json()["items"], client.get("/api/bootstrap").json()["people"],
               [client.get(f"/api/people/{pat['id']}/page").json()["person"]])
    assert [[p["side"] for p in found if p["id"] == pat["id"]] for found in answers] == [["Internal"]] * 3
    edited = people.update_person(ctx, pat["id"], {"role": "Buyer", "side": "Internal"})
    assert (edited["side"], edited["locked_fields"]) == ("Internal", ["role"])
    assert stored_side(ctx, pat["id"]) == "Customer"
    assert client.patch(f"/api/people/{pat['id']}", json={"side": "internal", "notes": "AP"}).status_code == 200
    assert stored_side(ctx, pat["id"]) == "Customer"
    moved = people.update_person(ctx, pat["id"], {"side": "Vendor"})
    assert (moved["side"], stored_side(ctx, pat["id"])) == ("Vendor", "Vendor")
    assert moved["locked_fields"] == ["role", "notes", "side"]


def test_the_people_file_and_the_matrix_put_colleagues_on_the_internal_side(ctx, vendors):
    """The people file's table is the organization's own people, and a Contacts row whose side is Internal, the
    organization's name or the older stored name is a colleague (no vendor as org); each is stored as Internal."""
    assert {r["side"] for r in people.parse_people_table(builders.CORE_MD)} == {"Internal"}
    ctx.settings.set("organization_name", "Acme Health")
    builders.make_matrix(matrix_path(ctx), [], [
        ["Quillstream", "Ann Lee", "Buyer", None, "Acme Health", None, None],
        ["Quillstream", "Bo Chen", "Buyer", None, "Customer", None, None],
        ["Quillstream", "Cy Dee", "Rep", None, "Vendor", None, None],
        ["Quillstream", "Di Eng", "Rep", None, "Partner", None, None],
    ])
    found = {r["name"]: r for r in people.read_contacts(ctx)}
    assert [(found[n]["side"], found[n]["org"]) for n in ("Ann Lee", "Bo Chen", "Cy Dee", "Di Eng")] == [
        ("Internal", None), ("Internal", None), ("Vendor", "Quillstream"), (None, "Quillstream")]
    people.seed(ctx)
    assert {stored_side(ctx, people.find_by_name(ctx, n)["id"]) for n in ("Ann Lee", "Bo Chen", "Amara Diallo")} == {
        "Internal"}


# ---------------------------------------------------------------------------
# Create, update, rename, list
# ---------------------------------------------------------------------------

def test_create_person_checks_and_cleans_input(ctx, vendors, changes):
    bad = [{"name": "  "}, {"name": "Priya [AP]"}, {"name": "x" * 121}, {"name": "Bo", "side": "Partner"},
           {"name": "Bo", "vendor_category_id": 999}, {"name": "Bo", "vendor_category_id": "abc"},
           {"name": "Bo", "vendor_category_id": True}, {"name": "Bo", "vendor_category_id": 10 ** 30}]
    for data in bad:
        with pytest.raises(ValueError):
            people.create_person(ctx, data)
    with pytest.raises(ValueError):
        people.create_person(ctx, ["Bo"])
    with pytest.raises(ValueError):
        people.create_person(ctx, {"name": "Bo"}, source="robot")
    bo = people.create_person(ctx, {"name": "  Bo   Chen ", "side": "reseller", "email": " bo@corvane.example ",
                                    "vendor_category_id": str(vendors["Kestrelware"]), "notes": "  line one\nline two "})
    assert bo == {"id": bo["id"], "name": "Bo Chen", "role": None, "org": None, "side": "Reseller",
                  "email": "bo@corvane.example", "vendor_category_id": vendors["Kestrelware"], "active": True,
                  "notes": "line one\nline two", "source": "manual", "locked_fields": []}
    assert changes[-1].people is True
    with pytest.raises(people.NameTaken):
        people.create_person(ctx, {"name": "BO  CHEN"})
    assert issubclass(people.NameTaken, ValueError)
    assert people.create_person(ctx, {"name": "Cy Dee", "active": False})["active"] is False


def test_creating_a_person_links_tasks_already_waiting_on_that_name(ctx, store):
    store.apply_ops(DAY, [up("t", "[ ] pay the invoice wait:[AP]")], "w1")
    assert store.get_block("t")["task"]["waiting_on"] is None
    ap = people.create_person(ctx, {"name": "ap"}, source="inline")
    assert ap["source"] == "inline"
    assert store.get_block("t")["task"]["waiting_on"] == ap["id"]


def test_rename_rewrites_wait_tokens_and_relinks_tasks(ctx, store, changes):
    greg = people.create_person(ctx, {"name": "Priya Raman", "role": "Buyer"})
    store.apply_ops(DAY, [up("t", "[ ] sign the PO wait:[Priya Raman]"),
                          up("n", "talked to wait:[priya raman] today", pos=2.0),
                          up("u", "[ ] countersign wait:[Priyanka Raman]", pos=3.0),
                          up("x", "note to delete wait:[Priya Raman]", pos=4.0)], "w1")
    delete(store, "x")
    assert store.get_block("n")["body"] == "talked to wait:[Priya Raman] today"   # canonical on save
    assert store.get_block("t")["task"]["waiting_on"] == greg["id"]
    assert store.get_block("u")["task"]["waiting_on"] is None
    changes.clear()
    renamed = people.update_person(ctx, greg["id"], {"name": "Priyanka Raman"})
    assert renamed["name"] == "Priyanka Raman" and renamed["locked_fields"] == ["name"]
    assert store.get_block("t")["body"] == "[ ] sign the PO wait:[Priyanka Raman]"
    assert store.get_block("n")["body"] == "talked to wait:[Priyanka Raman] today"
    assert store.get_block("x")["body"] == "note to delete wait:[Priyanka Raman]"  # deleted blocks too
    for bid in ("t", "u"):
        task = store.get_block(bid)["task"]
        assert (task["waiting_name"], task["waiting_on"]) == ("Priyanka Raman", greg["id"])
    assert people.find_by_name(ctx, "priya raman") is None
    assert people.find_by_name(ctx, "PRIYANKA RAMAN")["id"] == greg["id"]
    assert [p["id"] for p in search.search(ctx, "priyanka")["people"]] == [greg["id"]]
    assert any(c.people for c in changes) and any(DAY in c.days for c in changes)
    people.create_person(ctx, {"name": "AP"})
    with pytest.raises(people.NameTaken):
        people.update_person(ctx, greg["id"], {"name": "ap"})
    assert people.update_person(ctx, greg["id"], {"name": "priyanka raman"})["name"] == "priyanka raman"
    assert store.get_block("t")["body"] == "[ ] sign the PO wait:[priyanka raman]"
    assert store.get_block("t")["task"]["waiting_on"] == greg["id"]


def test_inactive_people_sort_last(ctx):
    for name in ("Cy Dee", "alma Ruiz", "Bo Chen"):
        people.create_person(ctx, {"name": name})
    alma = people.find_by_name(ctx, "Alma Ruiz")
    people.update_person(ctx, alma["id"], {"active": False})
    listed = people.list_people(ctx)
    assert [p["name"] for p in listed] == ["Bo Chen", "Cy Dee", "alma Ruiz"]
    assert [p["active"] for p in listed] == [True, True, False]
    assert listed[-1]["locked_fields"] == ["active"]
    people.update_person(ctx, alma["id"], {"active": "true"})
    assert [p["name"] for p in people.list_people(ctx)] == ["alma Ruiz", "Bo Chen", "Cy Dee"]


def test_lookups_and_errors(ctx, changes):
    greg = people.create_person(ctx, {"name": "Priya Raman"})
    assert people.get_person(ctx, greg["id"]) == greg == people.get_person(ctx, str(greg["id"]))
    for missing in (999, "abc", None, True, 10 ** 30):
        assert people.get_person(ctx, missing) is None
    assert people.find_by_name(ctx, "  Priya   Raman ")["id"] == greg["id"]
    assert people.find_by_name(ctx, "Priya") is None and people.find_by_name(ctx, "") is None
    with pytest.raises(LookupError):
        people.update_person(ctx, 999, {"role": "x"})
    with pytest.raises(LookupError):
        people.person_page(ctx, "nope")
    with pytest.raises(ValueError):
        people.update_person(ctx, greg["id"], ["role"])
    with pytest.raises(ValueError):
        people.update_person(ctx, greg["id"], {"name": ""})
    changes.clear()
    assert people.update_person(ctx, greg["id"], {"name": "Priya  Raman", "unknown": 1}) == greg
    assert changes == []                                            # nothing changed, nothing published


# ---------------------------------------------------------------------------
# Person page
# ---------------------------------------------------------------------------

def test_person_page_lists_tasks_and_mentions(ctx, store, vendors):
    caleb = people.create_person(ctx, {"name": "Caleb Nwosu", "side": "Vendor",
                                       "vendor_category_id": vendors["Quillstream"]})
    store.apply_ops("2026-10-20", [up("older", "[x] confirm the quote count wait:[Caleb Nwosu]"),
                                   up("head", "## Prep for the Caleb Nwosu call", pos=2.0)], "w1")
    store.apply_ops("2026-10-28", [up("old", "[ ] confirm scope wait:[Caleb Nwosu]"),
                                   up("plain", "Called Caleb Nwosu about the quote", pos=2.0),
                                   up("scottish", "Caleb Nwosuish is someone else", pos=3.0)], "w1")
    store.apply_ops(DAY, [up("open", "[ ] send revised form due:2026-11-06 wait:[Caleb Nwosu]"),
                          up("chip", "@Quillstream call, wait:[caleb nwosu] sends terms", pos=2.0),
                          up("other", "[ ] pull counts wait:[Bram de Vries]", pos=3.0),
                          up("gone", "Caleb Nwosu said hello", pos=4.0)], "w1")
    store.set_task_status("old", "done")
    delete(store, "gone")
    page = people.person_page(ctx, caleb["id"])
    assert page["person"] == people.get_person(ctx, caleb["id"])
    assert page["vendor"]["name"] == "Quillstream"
    assert [t["id"] for t in page["open_tasks"]] == ["open"]
    first = page["open_tasks"][0]
    assert (first["due"], first["age_days"], first["waiting_on"]) == ("2026-11-06", 0, caleb["id"])
    assert [(t["id"], t["closed_on"]) for t in page["closed_tasks"]] == [("old", DAY), ("older", "2026-10-20")]
    # a wait chip or the whole name; newest day first; listed tasks, deleted blocks, and "Scottish" left out
    assert [(m["day"], m["block"]["id"]) for m in page["mentions"]] == [
        (DAY, "chip"), ("2026-10-28", "plain"), ("2026-10-20", "head")]
    assert page["mentions"][0]["block"]["body"] == "@Quillstream call, wait:[Caleb Nwosu] sends terms"
    # marking someone inactive keeps their history
    people.update_person(ctx, caleb["id"], {"active": False})
    again = people.person_page(ctx, caleb["id"])
    assert [t["id"] for t in again["open_tasks"]] == ["open"] and len(again["mentions"]) == 3
    assert people.person_page(ctx, people.create_person(ctx, {"name": "Nobody Yet"})["id"])["vendor"] is None
