"""Store: saving ops, conflicts, deletes, restore, purge, days, outlines, category content."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from daybook import categories, dates, search

DAY = "2026-11-03"          # the clock fixture's today
PAST = "2026-10-28"


def up(bid, body, parent=None, pos=1.0, base=None, **fields):
    block = {"id": bid, "parent_id": parent, "position": pos, "body": body, "private": False,
             "collapsed": False, "task_ref": None, "conflict_of": None}
    block.update(fields)
    return {"op": "upsert", "base": base, "block": block}


def delete(bid, base=None):
    return {"op": "delete", "id": bid, "base": base}


@pytest.fixture
def cats(ctx):
    categories.first_run(ctx)
    return {c["name"]: c["id"] for c in categories.list_categories(ctx)}


@pytest.fixture
def changes(ctx):
    got = []
    ctx.events.subscribe(got.append)
    return got


def by_id(result):
    return {b["id"]: b for b in result["blocks"]}


def test_get_day_orders_parents_before_children(store):
    store.apply_ops(DAY, [up("c2", "second child", "p", 2.0), up("p", "# Title", None, 1.0),
                          up("c1", "first child", "p", 1.0), up("g", "grandchild", "c1", 1.0),
                          up("q", "last top", None, 5.0)], "w1")
    day = store.get_day(DAY)
    assert [b["id"] for b in day["blocks"]] == ["p", "c1", "g", "c2", "q"]
    assert day["date"] == DAY and day["is_today"] is True
    head = day["blocks"][0]
    assert (head["kind"], head["level"]) == ("heading", 1)
    assert set(day["counts"]) == {"open", "overdue", "waiting", "today", "next7"}
    assert store.get_day(PAST)["is_today"] is False


def test_bad_day_is_a_value_error(store):
    with pytest.raises(ValueError):
        store.get_day("2026-13-01")
    with pytest.raises(ValueError):
        store.apply_ops("nope", [], "w1")


def test_body_normalized_on_save(ctx, store, cats):
    now = dates.now_iso()
    with ctx.db.tx() as c:
        c.execute("INSERT INTO people(name, created_at, updated_at) VALUES('Caleb Nwosu', ?, ?)", (now, now))
    res = store.apply_ops(DAY, [up("a", "[X] call @osprey due:fri wait:[caleb nwosu]")], "w1")
    assert res["blocks"][0]["body"] == "[x] call @Quillstream due:2026-11-06 wait:[Caleb Nwosu]"


def test_unchanged_write_is_skipped(store, changes):
    first = store.apply_ops(DAY, [up("a", "hello")], "w1")["blocks"][0]
    changes.clear()
    again = store.apply_ops(DAY, [up("a", "hello", base=first["updated_at"])], "w1")
    assert again["blocks"][0]["updated_at"] == first["updated_at"]
    assert changes == []
    assert again["tasks_changed"] is False


def test_partial_upsert_keeps_stored_fields(store):
    store.apply_ops(DAY, [up("p", "parent"), up("a", "child", "p", 3.0, private=True)], "w1")
    store.apply_ops(DAY, [{"op": "upsert", "base": None, "block": {"id": "a", "body": "child edited"}}], "w1")
    b = store.get_block("a")
    assert (b["body"], b["parent_id"], b["position"], b["private"]) == ("child edited", "p", 3.0, True)


def test_upsert_of_another_days_block_is_refused(store):
    store.apply_ops(PAST, [up("a", "old note")], "w1")
    with pytest.raises(ValueError):
        store.apply_ops(DAY, [up("new", "kept?"), up("a", "moved")], "w1")
    assert store.get_block("new") is None          # one transaction: nothing applied
    assert store.get_block("a")["body"] == "old note"


def test_unknown_op_is_a_value_error(store):
    with pytest.raises(ValueError):
        store.apply_ops(DAY, [{"op": "explode"}], "w1")
    for bad in ("abc", float("nan"), float("inf")):
        with pytest.raises(ValueError):
            store.apply_ops(DAY, [up("a", "x", pos=bad)], "w1")
    with pytest.raises(ValueError):
        store.apply_ops(DAY, [{"op": "upsert", "block": {"body": "no id"}}], "w1")


def test_half_an_emoji_never_fails_a_batch(ctx, store):
    """E2: a lone UTF-16 surrogate (half an emoji) cannot be stored as UTF-8, and it used to fail
    the whole batch. It becomes U+FFFD and the rest of the batch saves; the two halves of one
    emoji sent as separate code points become that emoji."""
    hi, lo, bad = chr(0xD83D), chr(0xDE00), chr(0xFFFD)
    res = store.apply_ops(DAY, [up("a", "plain note"), up("b", "smile " + hi + " here", None, 2.0),
                                up("c", "whole " + hi + lo, None, 3.0)], "w" + hi)
    assert {b["id"]: b["body"] for b in res["blocks"]} == {
        "a": "plain note", "b": "smile " + bad + " here", "c": "whole " + chr(0x1F600)}
    assert store.get_block("b")["body"] == "smile " + bad + " here"
    assert ctx.db.scalar("SELECT updated_by FROM blocks WHERE id='b'") == "w" + bad
    # every other string in an op is safe too: ids, parent, task_ref, conflict_of, deletes
    res = store.apply_ops(DAY, [up("d" + lo, "odd id", "a" + hi, 4.0, task_ref="t" + hi, conflict_of=lo),
                                {"op": "delete", "id": "gone" + hi, "base": None}], "w1")
    [d] = res["blocks"]
    assert (d["id"], d["parent_id"], d["task_ref"], d["conflict_of"]) == ("d" + bad, None, "t" + bad, bad)
    assert store.append_block(DAY, "appended " + lo)["body"] == "appended " + bad
    assert [n["block_id"] for n in search.search(ctx, "smile")["notes"]] == ["b"]


def test_changes_are_published_after_commit(ctx, store, cats):
    seen = []
    ctx.events.subscribe(lambda ch: seen.append(ctx.db.in_tx))
    store.apply_ops(PAST, [up("t", "[ ] task @Quillstream")], "w1")
    store.append_block(DAY, "appended")
    store.set_task_status("t", "done")
    store.add_task_update("t")
    b = store.get_block("t")
    store.apply_ops(PAST, [delete("t", base=b["updated_at"])], "w1")
    store.restore_block("t")
    categories.update_category(ctx, cats["Quillstream"], {"name": "Quillstream Corp"})
    categories.create_category(ctx, "Tessaly")
    assert len(seen) >= 8 and not any(seen)


def test_parent_validation_and_cycle_guard(store):
    store.apply_ops(PAST, [up("other", "other day")], "w1")
    store.apply_ops(DAY, [up("child", "child first", "parent"), up("parent", "parent second", None, 0.5),
                          up("orphan", "no parent", "missing"), up("cross", "cross day", "other"),
                          up("self", "me", "self")], "w1")
    got = {b["id"]: b["parent_id"] for b in store.get_day(DAY)["blocks"]}
    assert got["child"] == "parent"                  # parent sent later in the same batch is fine
    assert got["orphan"] is None and got["cross"] is None and got["self"] is None
    store.apply_ops(DAY, [up("x", "x", "y"), up("y", "y", "x")], "w1")
    got = {b["id"]: b["parent_id"] for b in store.get_day(DAY)["blocks"]}
    assert None in (got["x"], got["y"])              # the cycle is broken
    store.apply_ops(DAY, [up("z", "z"), delete("z"), up("w", "under deleted", "z")], "w1")
    assert store.get_block("w")["parent_id"] is None


def test_conflict_keeps_text_as_sibling_copy(store):
    a = store.apply_ops(DAY, [up("a", "first", None, 1.0), up("n", "next", None, 2.0)], "w1")
    base = by_id(a)["a"]["updated_at"]
    store.apply_ops(DAY, [up("a", "edited in window one", base=base)], "w1")
    res = store.apply_ops(DAY, [up("a", "edited in window two", base=base, private=True)], "w2")
    assert len(res["conflicts"]) == 1
    conflict = res["conflicts"][0]
    assert conflict["id"] == "a"
    blocks = by_id(res)
    assert blocks["a"]["body"] == "edited in window one"           # stored block untouched
    copy = blocks[conflict["copy_id"]]
    assert copy["body"] == "edited in window two" and copy["private"] is True
    assert copy["conflict_of"] == "a" and copy["parent_id"] is None
    assert copy["position"] == pytest.approx(1.5)                   # halfway to the next sibling
    assert [b["id"] for b in store.get_day(DAY)["blocks"]] == ["a", conflict["copy_id"], "n"]


def test_a_stale_window_never_lowers_private(store):
    res = store.apply_ops(DAY, [up("x", "budget cap is 50k"), up("y", "other", None, 2.0)], "w1")
    base = {b["id"]: b["updated_at"] for b in res["blocks"]}
    store.apply_ops(DAY, [up("x", "budget cap is 50k", private=True, base=base["x"])], "w1")   # window 1: Ctrl+Shift+P
    store.apply_ops(DAY, [up("x", "budget cap is 50k", None, 3.0, base=base["x"])], "w2")      # window 2: stale Alt+Down
    assert store.get_block("x")["private"] is True
    assert store.get_block("x")["position"] == 3.0                    # the move itself still applies
    res = store.apply_ops(DAY, [up("x", "budget cap is 50k, CFO approved", base=base["x"])], "w3")
    copy = by_id(res)[res["conflicts"][0]["copy_id"]]
    assert copy["private"] is True and copy["eff_private"] is True
    # a window with the current base may still clear it
    current = store.get_block("x")["updated_at"]
    store.apply_ops(DAY, [up("x", "budget cap is 50k", None, 3.0, base=current, private=False)], "w2")
    assert store.get_block("x")["private"] is False


def test_a_stale_move_out_of_a_private_parent_stays_private(store):
    res = store.apply_ops(DAY, [up("h", "## renewal"), up("p", "internal", "h", private=True),
                                up("x", "cap is 50k", "h", 2.0)], "w1")
    base = by_id(res)["x"]["updated_at"]
    store.apply_ops(DAY, [up("x", "cap is 50k", "p", 1.0, base=base)], "w1")          # window 1: Tab under p
    assert store.get_block("x")["eff_private"] is True
    res = store.apply_ops(DAY, [up("x", "cap is 50k", "h", 3.5, base=base)], "w2")    # window 2: stale Alt+Down
    x = store.get_block("x")
    assert res["conflicts"] == [] and x["parent_id"] == "h"
    assert x["private"] is True and x["eff_private"] is True


def test_a_stale_upsert_of_a_deleted_private_block_restores_it_private(store):
    res = store.apply_ops(DAY, [up("x", "cap is 50k")], "w1")
    seen = by_id(res)["x"]
    store.apply_ops(DAY, [up("x", "cap is 50k", private=True, base=seen["updated_at"])], "w1")
    store.apply_ops(DAY, [delete("x", store.get_block("x")["updated_at"])], "w1")
    store.apply_ops(DAY, [up("x", "cap is 50k", base=seen["updated_at"], collapsed=True)], "w2")
    x = store.get_block("x")
    assert x["deleted_at"] is None and x["private"] is True and x["eff_private"] is True


def test_conflict_copy_of_an_update_stays_an_update(store):
    store.apply_ops(DAY, [up("t", "[ ] negotiate the cap", private=True)], "w1")
    u = store.add_task_update("t", "w1")
    store.apply_ops(DAY, [up(u["id"], "rep agreed to 3%", None, u["position"], base=u["updated_at"],
                             task_ref="t")], "w1")
    res = store.apply_ops(DAY, [up(u["id"], "rep said 4%", None, u["position"], base=u["updated_at"],
                                   task_ref="t")], "w2")
    copy = by_id(res)[res["conflicts"][0]["copy_id"]]
    assert copy["task_ref"] == "t" and copy["eff_private"] is True
    assert copy["ref_task"]["id"] == "t"
    detail = store.task_detail("t")
    ids = [e["block"]["id"] for g in detail["updates"] for e in g["entries"]]
    assert copy["id"] in ids


def test_conflict_copy_without_next_sibling_and_clearing_conflict_of(store):
    a = store.apply_ops(DAY, [up("p", "parent"), up("a", "only child", "p", 4.0)], "w1")
    base = by_id(a)["a"]["updated_at"]
    store.apply_ops(DAY, [up("a", "window one", "p", 4.0, base=base)], "w1")
    res = store.apply_ops(DAY, [up("a", "window two", "p", 4.0, base=base)], "w2")
    copy = by_id(res)[res["conflicts"][0]["copy_id"]]
    assert (copy["parent_id"], copy["position"]) == ("p", 5.0)
    cleared = store.apply_ops(DAY, [up(copy["id"], "window two", "p", 5.0, base=copy["updated_at"],
                                       conflict_of=None)], "w2")
    assert by_id(cleared)[copy["id"]]["conflict_of"] is None


def test_same_client_never_conflicts_with_itself(store):
    first = store.apply_ops(DAY, [up("a", "v1")], "w1")["blocks"][0]
    store.apply_ops(DAY, [up("a", "v2", base=first["updated_at"])], "w1")
    res = store.apply_ops(DAY, [up("a", "v3", base=first["updated_at"])], "w1")   # stale base, same window
    assert res["conflicts"] == []
    assert store.get_block("a")["body"] == "v3"


def test_the_same_stale_save_sent_again_never_lowers_private(store):
    """A window closing with an unsaved change sends it twice (the save when it hides, then the
    pagehide keepalive), and the next window may replay its crash journal: the same ops, as the
    same editor, with the same old base. The first send keeps the privacy another window set; the
    sends after it come from the editor that wrote the block last, but they must not lower it."""
    res = store.apply_ops(DAY, [up("x", "budget cap is 50k"), up("y", "other", None, 2.0)], "w1")
    base = by_id(res)["x"]["updated_at"]
    store.apply_ops(DAY, [up("x", "budget cap is 50k", private=True, base=base)], "w1")   # window 1: Ctrl+Shift+P
    stale = up("x", "budget cap is 50k", None, 3.0, base=base)                              # window 2: Alt+Down
    for _ in range(3):
        store.apply_ops(DAY, [stale], "w2")
        assert store.get_block("x")["private"] is True
    assert store.get_block("x")["position"] == 3.0
    current = store.get_block("x")["updated_at"]                     # the copy window 2 was answered
    store.apply_ops(DAY, [up("x", "budget cap is 50k", None, 3.0, base=current, private=False)], "w2")
    assert store.get_block("x")["private"] is False
    # privacy through a parent: a stale move out from under it, sent twice
    res = store.apply_ops(DAY, [up("h", "## renewal", None, 5.0), up("p", "internal", "h", private=True),
                                up("z", "cap is 60k", "h", 2.0)], "w1")
    zbase = by_id(res)["z"]["updated_at"]
    store.apply_ops(DAY, [up("z", "cap is 60k", "p", 1.0, base=zbase)], "w1")             # window 1: Tab under p
    out = up("z", "cap is 60k", "h", 3.5, base=zbase)                                     # window 2: stale Alt+Down
    store.apply_ops(DAY, [out], "w2")
    store.apply_ops(DAY, [out], "w2")
    z = store.get_block("z")
    assert z["parent_id"] == "h" and z["eff_private"] is True


def test_the_same_stale_text_sent_again_makes_one_conflicting_copy(store):
    """The save on hide and the pagehide keepalive of a closing window, then its crash journal
    replayed by the next window: one conflicting copy of that text, not one per send."""
    first = store.apply_ops(DAY, [up("a", "v1"), up("n", "next", None, 2.0)], "w1")["blocks"][0]
    store.apply_ops(DAY, [up("a", "v2 from window one", base=first["updated_at"])], "w1")
    stale = up("a", "v1 and more from window two", base=first["updated_at"])
    answers = [store.apply_ops(DAY, [stale], "w2") for _ in range(3)]
    copies = [b for b in store.get_day(DAY)["blocks"] if b["conflict_of"] == "a"]
    assert [c["body"] for c in copies] == ["v1 and more from window two"]
    assert [r["conflicts"] for r in answers] == [[{"id": "a", "copy_id": copies[0]["id"]}]] * 3
    assert {"a", copies[0]["id"]} <= set(by_id(answers[2]))
    assert store.get_block("a")["body"] == "v2 from window one"
    # other text, or a copy that must be private now while the earlier one is not, gets a new copy
    res = store.apply_ops(DAY, [up("a", "v1 typed differently", base=first["updated_at"])], "w3")
    assert len(res["conflicts"]) == 1 and res["conflicts"][0]["copy_id"] != copies[0]["id"]
    current = store.get_block("a")
    store.apply_ops(DAY, [up("a", current["body"], base=current["updated_at"], private=True)], "w1")
    res = store.apply_ops(DAY, [stale], "w2")
    copy = by_id(res)[res["conflicts"][0]["copy_id"]]
    assert copy["id"] != copies[0]["id"] and copy["private"] is True


def test_identical_body_never_conflicts(store):
    first = store.apply_ops(DAY, [up("a", "same text", None, 1.0)], "w1")["blocks"][0]
    store.apply_ops(DAY, [up("a", "same text", None, 2.0, base=first["updated_at"])], "w1")
    res = store.apply_ops(DAY, [up("a", "same text", None, 7.0, base="stale")], "w2")
    assert res["conflicts"] == []
    assert store.get_block("a")["position"] == 7.0
    # a raw body that normalizes to the stored one is identical too
    store.apply_ops(DAY, [up("b", "due:2026-11-06")], "w1")
    assert store.apply_ops(DAY, [up("b", "due:fri", base="stale")], "w2")["conflicts"] == []


def test_stale_delete_from_another_window_is_refused(store):
    first = store.apply_ops(DAY, [up("a", "v1")], "w1")["blocks"][0]
    store.apply_ops(DAY, [up("a", "v2", base=first["updated_at"])], "w1")
    res = store.apply_ops(DAY, [delete("a", base=first["updated_at"])], "w2")
    assert res["kept"] == ["a"] and res["deleted"] == []
    assert by_id(res)["a"]["body"] == "v2"
    assert store.get_block("a")["deleted_at"] is None
    # with the current base the delete goes through
    current = store.get_block("a")["updated_at"]
    assert store.apply_ops(DAY, [delete("a", base=current)], "w2")["deleted"] == ["a"]


def test_delete_moves_live_children_to_the_parent_in_order(store):
    store.apply_ops(DAY, [up("top", "# Top", None, 1.0), up("p", "parent", "top", 1.0),
                          up("c1", "child one", "p", 1.0), up("c2", "child two", "p", 2.0),
                          up("g", "grandchild", "c1", 1.0), up("n", "next sibling", "top", 2.0)], "w1")
    res = store.apply_ops(DAY, [delete("p")], "w1")
    assert res["deleted"] == ["p"]
    moved = by_id(res)
    assert set(moved) == {"c1", "c2"}
    assert moved["c1"]["parent_id"] == "top" and moved["c2"]["parent_id"] == "top"
    assert 1.0 < moved["c1"]["position"] < moved["c2"]["position"] < 2.0
    assert [b["id"] for b in store.get_day(DAY)["blocks"]] == ["top", "c1", "g", "c2", "n"]
    assert store.get_block("g")["parent_id"] == "c1"


def test_delete_unknown_id_is_ignored(store):
    res = store.apply_ops(DAY, [delete("nobody")], "w1")
    assert res["deleted"] == [] and res["kept"] == [] and res["blocks"] == []


def test_upsert_restores_a_soft_deleted_block(store):
    store.apply_ops(DAY, [up("a", "text")], "w1")
    store.apply_ops(DAY, [delete("a")], "w1")
    assert store.get_day(DAY)["blocks"] == []
    res = store.apply_ops(DAY, [up("a", "text again", base="whatever")], "w2")
    assert res["blocks"][0]["deleted_at"] is None
    assert store.get_block("a")["body"] == "text again"


def test_recently_deleted_restore_and_purge(clock, ctx, store):
    store.apply_ops(DAY, [up("p", "parent note"), up("c", "child note", "p"), up("e", "")], "w1")
    store.apply_ops(DAY, [delete("c"), delete("e")], "w1")
    clock.advance(minutes=5)
    store.apply_ops(DAY, [delete("p")], "w1")
    gone = store.recently_deleted()
    assert [g["id"] for g in gone] == ["p", "c"]              # newest first, blank block left out
    assert gone[1] == {"id": "c", "day": DAY, "text": "child note", "kind": "bullet",
                       "deleted_at": gone[1]["deleted_at"]}
    restored = store.restore_block("c")                         # parent is deleted: top level, at the end
    assert restored["deleted_at"] is None and restored["parent_id"] is None
    assert store.get_day(DAY)["blocks"][-1]["id"] == "c"
    with pytest.raises(LookupError):
        store.restore_block("nobody")
    clock.advance(days=31)
    assert store.recently_deleted() == []
    store.apply_ops("2026-12-04", [up("n", "a note today")], "w1")   # in use today: the clock is believed
    assert store.purge_deleted() == 2                          # p and e
    assert store.get_block("p") is None and store.get_block("e") is None
    assert store.get_block("c") is not None
    fts = ctx.db.scalar("SELECT COUNT(*) FROM search_fts WHERE rowid=?", (search.block_rowid("p"),))
    assert fts == 0
    assert store.purge_deleted() == 0


def test_restored_top_level_block_returns_to_its_place(store):
    res = store.apply_ops(DAY, [up("a", "first"), up("m", "middle", None, 2.0), up("z", "last", None, 3.0)], "w1")
    store.apply_ops(DAY, [delete("m", by_id(res)["m"]["updated_at"])], "w1")
    store.restore_block("m")
    assert [b["id"] for b in store.get_day(DAY)["blocks"]] == ["a", "m", "z"]


def test_purge_keeps_updates_of_a_private_task_private(clock, store):
    store.apply_ops(PAST, [up("t", "[ ] secret task", private=True)], "w1")
    upd = store.add_task_update("t")
    assert upd["eff_private"] is True and upd["private"] is False
    store.apply_ops(PAST, [delete("t")], "w1")
    clock.advance(days=31)
    store.apply_ops("2026-11-28", [up("n", "a note today")], "w1")
    store.purge_deleted()
    assert store.get_block(upd["id"])["eff_private"] is True


def test_purge_skips_when_the_clock_jumped_ahead(clock, ctx, store, caplog):
    store.apply_ops(DAY, [up("a", "deleted today")], "w1")
    store.apply_ops(DAY, [delete("a")], "w1")
    clock.advance(days=365)                     # nothing written for a year: the clock is wrong, not the notes old
    with caplog.at_level("WARNING", logger="daybook.store"):
        assert store.purge_deleted() == 0
    assert store.get_block("a") is not None
    assert "purge skipped" in caplog.text
    assert not ctx.settings.is_stored("last_purge_at")


def test_purge_skips_when_the_clock_went_back(clock, ctx, store, caplog):
    store.apply_ops(DAY, [up("a", "deleted long ago")], "w1")
    store.apply_ops(DAY, [delete("a")], "w1")
    clock.advance(days=31)
    store.apply_ops("2026-12-04", [up("n", "a note today")], "w1")
    later = (clock.now + timedelta(days=200)).isoformat(timespec="microseconds")
    ctx.settings.set("last_purge_at", later)    # a purge ran while the clock was 200 days ahead
    with caplog.at_level("WARNING", logger="daybook.store"):
        assert store.purge_deleted() == 0
    assert store.get_block("a") is not None
    assert "purge skipped" in caplog.text
    assert ctx.settings.get("last_purge_at") == later


def test_purge_records_when_it_ran(clock, ctx, store):
    assert store.purge_deleted() == 0           # nothing written yet: nothing to purge, and no clock to doubt
    assert ctx.settings.get("last_purge_at") == clock.now.isoformat(timespec="microseconds")


def test_days_rows_follow_live_blocks(ctx, store):
    store.apply_ops(DAY, [up("a", "x")], "w1")
    assert store.days_with_content() == [DAY]
    store.apply_ops(DAY, [delete("a")], "w1")
    assert store.days_with_content() == []
    store.restore_block("a")
    assert store.days_with_content(DAY, DAY) == [DAY]


def test_change_lists_categories_before_and_after(store, cats, changes):
    store.apply_ops(DAY, [up("a", "@Quillstream quote in")], "w1")
    changes.clear()
    store.apply_ops(DAY, [up("a", "@Kestrelware quote in", base="x")], "w1")
    assert len(changes) == 1
    ch = changes[0]
    assert ch.days == {DAY}
    assert ch.category_ids == {cats["Quillstream"], cats["Kestrelware"]}
    assert ch.tasks is False


def test_response_counts_are_for_now(store):
    res = store.apply_ops(PAST, [up("t", "[ ] old task due:2026-10-30")], "w1")
    assert res["tasks_changed"] is True
    assert res["counts"]["open"] == 1 and res["counts"]["overdue"] == 1


def test_append_block_top_level_and_child(store, cats):
    store.apply_ops(DAY, [up("a", "first", None, 3.0), up("p", "parent", None, 4.0), up("c", "kid", "p", 9.0)], "w1")
    top = store.append_block(DAY, "note on @quillstream")
    assert top["parent_id"] is None and top["position"] == 5.0
    assert top["body"] == "note on @Quillstream"
    child = store.append_block(DAY, "another kid", parent_id="p")
    assert child["parent_id"] == "p" and child["position"] == 10.0
    first = store.append_block(PAST, "empty day")
    assert first["position"] == 1.0


def test_get_block_and_blocks_by_ids(store):
    store.apply_ops(DAY, [up("a", "one"), up("b", "two", None, 2.0)], "w1")
    store.apply_ops(DAY, [delete("b")], "w1")
    assert store.get_block("b")["deleted_at"] is not None      # live or deleted
    assert [b["id"] for b in store.blocks_by_ids(["b", "zzz", "a"])] == ["b", "a"]
    assert store.get_block("zzz") is None


def test_history_month_and_day_stats(clock, store):
    store.apply_ops(PAST, [up("h", "## Morning"), up("t1", "[ ] call AP", "h"), up("e", "[ ] ")], "w1")
    store.apply_ops("2026-10-29", [up("x", "@Unknown tag only note")], "w1")
    store.set_task_status("t1", "done")                       # closed today, Nov 3
    store.apply_ops(DAY, [up("y", "today")], "w1")
    stats = store.day_stats(PAST)
    assert stats == {"notes": 2, "opened": 2, "closed": 0, "first_line": "Morning"}
    month = store.history_month("2026-10")
    assert month["month"] == "2026-10"
    assert [d["date"] for d in month["days"]] == [PAST, "2026-10-29"]
    assert month["days"][1]["first_line"] == "Unknown tag only note"
    assert store.day_stats(DAY)["closed"] == 1
    with pytest.raises(ValueError):
        store.history_month("2026-13")


def test_history_lists_a_day_whose_only_activity_is_a_closed_task(clock, store):
    store.apply_ops(PAST, [up("t", "[ ] task one")], "w1")
    clock.set(datetime(2026, 11, 2, 10, 0))
    store.set_task_status("t", "done")          # checked on the Radar; no note that day
    clock.set(datetime(2026, 11, 3, 15, 42))
    days = {d["date"]: d for d in store.history_month("2026-11")["days"]}
    assert days.get("2026-11-02", {}).get("closed") == 1
    assert days["2026-11-02"]["notes"] == 0 and days["2026-11-02"]["first_line"] == ""
    assert list(days) == ["2026-11-02"]
    assert [d["date"] for d in store.history_month("2026-10")["days"]] == [PAST]


def test_day_outline_forest_and_private(store):
    store.apply_ops(DAY, [up("a", "public"), up("b", "secret", None, 2.0, private=True),
                          up("b1", "secret child", "b"), up("a1", "public child", "a")], "w1")
    forest = store.day_outline(DAY)
    assert [e["block"]["id"] for e in forest] == ["a", "b"]
    assert [e["block"]["id"] for e in forest[1]["children"]] == ["b1"]
    public = store.day_outline(DAY, include_private=False)
    assert [e["block"]["id"] for e in public] == ["a"]
    assert public[0]["children"][0]["block"]["id"] == "a1"


def test_category_content_timeline_tasks_and_privacy(clock, store, cats):
    val = cats["Quillstream"]
    store.apply_ops(PAST, [up("h", "## @Quillstream call", None, 1.0), up("n1", "annual invoicing", "h", 1.0),
                           up("p1", "pricing secret", "h", 2.0, private=True), up("p2", "under secret", "p1"),
                           up("t1", "[ ] send form due:2026-11-06", "h", 3.0),
                           up("x", "unrelated", None, 2.0), up("s", "## Side", None, 3.0),
                           up("deep", "nested @quillstream mention", "s"),
                           up("t2", "[x] confirm scope @Quillstream", None, 4.0),
                           up("t3", "[ ] private ask @Quillstream", None, 5.0, private=True)], "w1")
    upd = store.add_task_update("t1")
    store.apply_ops(DAY, [up(upd["id"], "rep confirmed", base=upd["updated_at"], task_ref="t1",
                             position=upd["position"]), up("u1", "domain allowance", upd["id"])], "w1")
    full = store.category_content(val, include_private=True)
    assert [g["day"] for g in full["timeline"]] == [DAY, PAST]           # newest day first
    today_roots = [e["block"]["id"] for e in full["timeline"][0]["entries"]]
    assert today_roots == [upd["id"]]                                      # update blocks count
    assert full["timeline"][0]["entries"][0]["children"][0]["block"]["id"] == "u1"
    past = full["timeline"][1]["entries"]
    assert [e["block"]["id"] for e in past] == ["h", "deep", "t2", "t3"]   # document order
    assert [e["block"]["id"] for e in past[0]["children"]] == ["n1", "p1", "t1"]
    assert {t["id"] for t in full["open_tasks"]} == {"t1", "t3"}
    assert [t["id"] for t in full["closed_tasks"]] == ["t2"]
    assert full["category"]["name"] == "Quillstream" and full["last_change"]

    public = store.category_content(val, include_private=False, closed_within_days=90)
    past = public["timeline"][1]["entries"]
    assert [e["block"]["id"] for e in past] == ["h", "deep", "t2"]
    assert [e["block"]["id"] for e in past[0]["children"]] == ["n1", "t1"]
    assert [t["id"] for t in public["open_tasks"]] == ["t1"]
    clock.advance(days=100)
    assert store.category_content(val, include_private=False, closed_within_days=90)["closed_tasks"] == []
    with pytest.raises(LookupError):
        store.category_content(99999, include_private=True)


def test_library_rows(store, cats):
    store.apply_ops(PAST, [up("a", "@Kestrelware population basis"), up("t", "[ ] pull counts @Kestrelware", None, 2.0)], "w1")
    store.apply_ops(DAY, [up("b", "@Kestrelware follow up")], "w1")
    rows = {r["name"]: r for r in store.library("vendor")}
    assert set(rows) == {"Kestrelware", "Mossgate", "Quillstream"}
    assert rows["Kestrelware"]["open_tasks"] == 1 and rows["Kestrelware"]["last_note_day"] == DAY
    assert rows["Quillstream"]["open_tasks"] == 0 and rows["Quillstream"]["last_note_day"] is None
    assert set(rows["Kestrelware"]) == {"id", "name", "kind", "aliases", "color", "pinned", "hidden",
                                   "folder_missing", "open_tasks", "last_note_day"}
    assert "Helpdesk" in {r["name"] for r in store.library("topic")}
    with pytest.raises(ValueError):
        store.library("planet")


def test_lookups(ctx, store, cats):
    look = store.category_lookup()
    assert look("osprey") == "Quillstream" and look("TALMERE") == "Mossgate" and look("nope") is None
    assert store.category_id_for("Quillstream's") == cats["Quillstream"]
    assert store.category_id_for("Nobody") is None
    now = dates.now_iso()
    with ctx.db.tx() as c:
        c.execute("INSERT INTO people(name, created_at, updated_at) VALUES('Priya Raman', ?, ?)", (now, now))
    assert store.person_lookup()("priya   raman") == "Priya Raman"


def test_recompute_all_rebuilds_derived_state(ctx, store, cats):
    store.apply_ops(DAY, [up("a", "@Quillstream note"), up("b", "child", "a")], "w1")
    with ctx.db.tx() as c:
        c.execute("DELETE FROM block_categories")
        c.execute("DELETE FROM search_fts")
    store.recompute_all()
    assert store.get_block("b")["categories"] == [{"id": cats["Quillstream"], "inherited": True}]
    assert search.search(ctx, "child")["notes"][0]["block_id"] == "b"
