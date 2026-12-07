"""Search: safe FTS5 queries, grouped results, escaped snippets, speed (SPEC 7.6)."""
from __future__ import annotations

import random
import re
import time
from datetime import date, timedelta
from pathlib import Path

import pytest

from daybook import categories, dates, search

DAY = "2026-11-03"
PAST = "2026-10-20"


def up(bid, body, parent=None, pos=1.0, base=None, **fields):
    block = {"id": bid, "parent_id": parent, "position": pos, "body": body, "private": False,
             "collapsed": False, "task_ref": None, "conflict_of": None}
    block.update(fields)
    return {"op": "upsert", "base": base, "block": block}


def add_person(ctx, name, role=None, org=None, email=None):
    now = dates.now_iso()
    with ctx.db.tx() as c:
        pid = c.execute("INSERT INTO people(name, role, org, email, created_at, updated_at) VALUES(?,?,?,?,?,?)",
                        (name, role, org, email, now, now)).lastrowid
        search.index_person(c, c.execute("SELECT * FROM people WHERE id=?", (pid,)).fetchone())
    return pid


@pytest.mark.parametrize("raw,expected", [
    ("PO-1234", '"PO-1234"*'),
    ("due:fri", '"due:fri"*'),
    ('"', None),
    ('a"b', '"a""b"*'),
    ("*", None),
    ("OR", '"OR"*'),
    ("NEAR(", '"NEAR("*'),
    ("", None),
    (None, None),
    ("   ", None),
    ("- -- ,;", None),
    ("kestrelware counts", '"kestrelware"* "counts"*'),
    ('"annual invoicing" rep', '"annual invoicing" "rep"*'),
    ('"  spaced   phrase " x', '"spaced phrase" "x"'),
    ('"unbalanced quote', '"""unbalanced"* "quote"*'),
    ('"one" "two', '"one" """two"*'),
    ('""', None),
    ("a", '"a"'),                                  # one letter: exact, not every word starting with a
    ("-a b2", '"-a" "b2"*'),
])
def test_fts_query_quoting(raw, expected):
    assert search.fts_query(raw) == expected


def test_fts_query_keeps_the_first_terms_only():
    words = [f"w{i}" for i in range(40)]
    query = search.fts_query(" ".join(words))
    assert query == " ".join(f'"{w}"*' for w in words[:search.MAX_TERMS])
    assert search.MAX_TERMS == 12


def test_hits_within_a_day_follow_document_order(ctx, store):
    store.apply_ops(DAY, [up("h1", "## Quillstream call"), up("k1", "kiwi pricing", "h1"), up("k2", "kiwi terms", "h1", 2.0),
                          up("h2", "## Kestrelware call", None, 2.0), up("k3", "kiwi counts", "h2"),
                          up("k0", "kiwi first", None, 0.5)], "w1")
    store.apply_ops(PAST, [up("p1", "kiwi older")], "w1")
    assert [n["block_id"] for n in search.search(ctx, "kiwi")["notes"]] == ["k0", "k1", "k2", "k3", "p1"]


def test_a_huge_block_and_a_pasted_paragraph_stay_fast(ctx, store):
    words = ("the a to of and for in on with is was renewal quote invoice seats contract license audit vendor "
             "procurement pricing notice order form addendum data security review budget approval").split()
    huge = " ".join(words[i % len(words)] for i in range(40000))          # one pasted block of about 200 KB
    store.apply_ops(DAY, [up("big", huge), up("small", "the renewal quote", None, 2.0)], "w1")
    started = time.perf_counter()
    res = search.search(ctx, "the")
    took = (time.perf_counter() - started) * 1000
    assert {n["block_id"] for n in res["notes"]} == {"big", "small"}
    assert all("<mark>" in n["snippet"].lower() for n in res["notes"])
    assert took < 200, f"search took {took:.0f} ms"
    started = time.perf_counter()
    search.search(ctx, huge[:5000])                                        # the search page searches as you type
    took = (time.perf_counter() - started) * 1000
    assert took < 200, f"search took {took:.0f} ms"


@pytest.mark.parametrize("q", [
    "PO-1234", "due:fri", '"', 'a"b', "*", "OR", "NEAR(", "AND", "NOT x", "x NOT", "^start", "col:term",
    "text:hello", "(", ")", "{", "a OR b", 'NEAR("a" "b", 3)', "\x00", "été", "\U0001F600 emoji",
    "x" * 5000, "a " * 400, "%_%", "' OR 1=1 --", "", None, 123,
])
def test_search_never_raises(ctx, store, q):
    store.apply_ops(DAY, [up("a", "PO-1234 sent to AP due:fri"), up("b", "a OR b NEAR(x)", None, 2.0)], "w1")
    res = search.search(ctx, q)
    assert set(res) == {"q", "took_ms", "notes", "tasks", "categories", "people"}
    assert isinstance(res["took_ms"], float)


def test_nul_characters_are_ignored_without_an_error(ctx, store, caplog):
    store.apply_ops(DAY, [up("a", "renewal quote from the rep")], "w1")
    with caplog.at_level("ERROR", logger="daybook.search"):
        res = search.search(ctx, "renewal\x00 quote\x00")
    assert [n["block_id"] for n in res["notes"]] == ["a"]
    assert not [r for r in caplog.records if r.levelname == "ERROR"]
    assert search.fts_query("a\x00b") == '"a" "b"'


def test_search_never_raises_with_odd_filters(ctx, store):
    store.apply_ops(DAY, [up("a", "renewal note")], "w1")
    res = search.search(ctx, "renewal", category_id="abc", date_from="bad", date_to=7, limit="many")
    assert [n["block_id"] for n in res["notes"]] == ["a"]


def test_results_are_grouped(ctx, store):
    categories.first_run(ctx)
    pid = add_person(ctx, "Caleb Nwosu", "Account Manager", "Quillstream", "caleb.nwosu@quillstream.example")
    store.apply_ops(DAY, [up("h", "## @Quillstream call"), up("n", "annual invoicing confirmed", "h"),
                          up("t", "[ ] send invoicing form wait:[Caleb Nwosu]", "h", 2.0)], "w1")
    res = search.search(ctx, "invoicing")
    assert [n["block_id"] for n in res["notes"]] == ["n"]                  # task blocks are not notes
    note = res["notes"][0]
    val = store.category_id_for("Quillstream")
    assert note["day"] == DAY and note["kind"] == "bullet" and note["categories"] == [val]
    assert note["eff_private"] is False and "<mark>invoicing</mark>" in note["snippet"]
    assert [t["id"] for t in res["tasks"]] == ["t"]
    assert res["tasks"][0]["status"] == "open" and "<mark>" in res["tasks"][0]["snippet"]
    by_alias = search.search(ctx, "osprey")
    assert [c["name"] for c in by_alias["categories"]] == ["Quillstream"]
    assert by_alias["categories"][0]["token"] == "@Quillstream"
    people = search.search(ctx, "account manager")
    assert [p["id"] for p in people["people"]] == [pid]
    assert people["people"][0]["locked_fields"] == [] and people["people"][0]["active"] is True
    assert search.search(ctx, "caleb")["people"][0]["name"] == "Caleb Nwosu"


def test_snippets_are_html_escaped(ctx, store):
    store.apply_ops(DAY, [up("a", "<script>alert(1)</script> PO-1234 & more")], "w1")
    snippet = search.search(ctx, "PO-1234")["notes"][0]["snippet"]
    assert "<script>" not in snippet
    assert "&lt;script&gt;" in snippet and "&amp;" in snippet
    assert "<mark>PO-1234</mark>" in snippet


def test_filters(ctx, store):
    categories.first_run(ctx)
    store.apply_ops(PAST, [up("a", "@Kestrelware renewal quote"), up("t1", "[x] renewal signed @Kestrelware", None, 2.0)], "w1")
    store.apply_ops(DAY, [up("b", "@Quillstream renewal quote"), up("t2", "[ ] renewal follow up", None, 2.0)], "w1")
    hy = store.category_id_for("Kestrelware")
    assert [n["block_id"] for n in search.search(ctx, "renewal", category_id=hy)["notes"]] == ["a"]
    assert [n["block_id"] for n in search.search(ctx, "renewal", date_from="2026-11-01")["notes"]] == ["b"]
    assert [n["block_id"] for n in search.search(ctx, "renewal", date_to="2026-10-31")["notes"]] == ["a"]
    assert [n["block_id"] for n in search.search(ctx, "renewal")["notes"]] == ["b", "a"]     # newest first
    open_only = search.search(ctx, "renewal", open_only=True)
    assert open_only["notes"] == [] and [t["id"] for t in open_only["tasks"]] == ["t2"]
    both = search.search(ctx, "renewal")
    assert [t["id"] for t in both["tasks"]] == ["t2", "t1"]                                 # open first
    assert len(search.search(ctx, "renewal", limit=1)["notes"]) == 1


def test_index_follows_edits_and_deletes(ctx, store):
    res = store.apply_ops(DAY, [up("a", "quote from the reseller")], "w1")
    a = res["blocks"][0]
    store.apply_ops(DAY, [up("a", "invoice from the reseller", base=a["updated_at"])], "w1")
    assert search.search(ctx, "quote")["notes"] == []
    assert [n["block_id"] for n in search.search(ctx, "invoice")["notes"]] == ["a"]
    a = store.get_block("a")
    store.apply_ops(DAY, [{"op": "delete", "id": "a", "base": a["updated_at"]}], "w1")
    assert search.search(ctx, "invoice")["notes"] == []
    store.restore_block("a")
    assert [n["block_id"] for n in search.search(ctx, "invoice")["notes"]] == ["a"]


def test_phrase_and_prefix_matching(ctx, store):
    store.apply_ops(DAY, [up("a", "annual invoicing in writing"), up("b", "invoicing was annual", None, 2.0)], "w1")
    assert [n["block_id"] for n in search.search(ctx, '"annual invoicing"')["notes"]] == ["a"]
    assert {n["block_id"] for n in search.search(ctx, "invoic")["notes"]} == {"a", "b"}
    assert {n["block_id"] for n in search.search(ctx, "PO-12")["notes"]} == set()


def test_tags_and_dates_are_searchable_as_text(ctx, store):
    categories.first_run(ctx)
    store.apply_ops(DAY, [up("t", "[ ] counts @[Cloud suite rollout] due:2026-11-16")], "w1")
    assert [t["id"] for t in search.search(ctx, "suite rollout")["tasks"]] == ["t"]
    assert [t["id"] for t in search.search(ctx, "Nov 16")["tasks"]] == ["t"]


def test_people_rows_can_be_removed_and_everything_rebuilt(ctx, store):
    pid = add_person(ctx, "Bram de Vries", "Account Executive", "Kestrelware")
    assert search.search(ctx, "vries")["people"][0]["id"] == pid
    with ctx.db.tx() as c:
        search.remove_person(c, pid)
    assert search.search(ctx, "vries")["people"] == []
    store.apply_ops(DAY, [up("a", "call Bram about counts")], "w1")
    with ctx.db.tx() as c:
        search.rebuild(c)
    assert search.search(ctx, "vries")["people"][0]["id"] == pid
    assert [n["block_id"] for n in search.search(ctx, "counts")["notes"]] == ["a"]


def test_category_rows_follow_renames(ctx):
    cat = categories.create_category(ctx, "Driftline", "vendor")
    categories.update_category(ctx, cat["id"], {"name": "Driftline Inc", "aliases": ["DDOG"]})
    assert [c["id"] for c in search.search(ctx, "ddog")["categories"]] == [cat["id"]]
    with ctx.db.tx() as c:
        search.remove_category(c, cat["id"])
    assert search.search(ctx, "ddog")["categories"] == []


def test_search_is_fast_on_20000_blocks(ctx):
    words = ["renewal", "quote", "invoice", "receipt", "seats", "contract", "license", "audit"]
    now = dates.now_iso()
    rows = []
    for i in range(20000):
        day = (date(2025, 9, 1) + timedelta(days=i // 50)).isoformat()      # 400 days, 50 blocks a day
        body = f"note {i} about the {words[i % 8]} for vendor{i % 300} with PO-{i}"
        if i % 500 == 0:
            body += " zebra"
        rows.append((f"blk{i:05d}", day, None, float(i % 50), "bullet", 0, body, now, now))
    with ctx.db.tx() as c:
        c.executemany("INSERT INTO blocks(id, day, parent_id, position, kind, level, body, created_at, updated_at)"
                      " VALUES(?,?,?,?,?,?,?,?,?)", rows)
        search.index_blocks(c, [{"id": r[0], "day": r[1], "body": r[6], "deleted_at": None} for r in rows])

    started = time.perf_counter()
    rare = search.search(ctx, "zebra")
    took = (time.perf_counter() - started) * 1000
    assert len(rare["notes"]) == 40
    assert took < 200, f"search took {took:.1f} ms"

    started = time.perf_counter()
    common = search.search(ctx, "renewal")
    took = (time.perf_counter() - started) * 1000
    assert len(common["notes"]) == 50 and common["notes"][0]["day"] == rows[-1][1]
    assert took < 200, f"search took {took:.1f} ms"

    started = time.perf_counter()
    everywhere = search.search(ctx, "note")                 # worst case: every block matches
    took = (time.perf_counter() - started) * 1000
    assert len(everywhere["notes"]) == 50
    assert took < 200, f"search took {took:.1f} ms"


def test_one_letter_and_pasted_searches_are_fast_on_20000_blocks(ctx):
    words = re.findall(r"[A-Za-z][A-Za-z']+", (Path(__file__).resolve().parents[1] / "SPEC.md").read_text(encoding="utf-8"))
    rng, now, rows = random.Random(11), dates.now_iso(), []
    for i in range(20000):
        day = (date(2025, 9, 1) + timedelta(days=i // 50)).isoformat()
        k = rng.randint(8, 40)
        j = rng.randrange(0, len(words) - k)
        rows.append((f"blk{i:05d}", day, None, float(i % 50), "bullet", 0, " ".join(words[j:j + k]), now, now))
    with ctx.db.tx() as c:
        c.executemany("INSERT INTO blocks(id, day, parent_id, position, kind, level, body, created_at, updated_at)"
                      " VALUES(?,?,?,?,?,?,?,?,?)", rows)
        search.index_blocks(c, [{"id": r[0], "day": r[1], "body": r[6], "deleted_at": None} for r in rows])
    for q in ("a", "s", "t", " ".join(words)[:5000]):      # the search page searches as you type: a paste is one query
        started = time.perf_counter()
        search.search(ctx, q)
        took = (time.perf_counter() - started) * 1000
        assert took < 200, f"search for {q[:20]!r} took {took:.0f} ms"
