"""Structural scope (SPEC 6) and private inheritance (SPEC 5), as recomputed by the store."""
from __future__ import annotations

from datetime import datetime

import pytest

from daybook import categories

DAY = "2026-11-03"
PAST = "2026-10-28"


def up(bid, body, parent=None, pos=1.0, base=None, **fields):
    block = {"id": bid, "parent_id": parent, "position": pos, "body": body, "private": False,
             "collapsed": False, "task_ref": None, "conflict_of": None}
    block.update(fields)
    return {"op": "upsert", "base": base, "block": block}


@pytest.fixture
def cats(ctx):
    categories.first_run(ctx)
    return {c["name"]: c["id"] for c in categories.list_categories(ctx)}


@pytest.fixture
def changes(ctx):
    got = []
    ctx.events.subscribe(got.append)
    return got


def cat_ids(store, bid):
    return [c["id"] for c in store.get_block(bid)["categories"]]


def flags(store, bid):
    return [(c["id"], c["inherited"]) for c in store.get_block(bid)["categories"]]


def eff(store, bid):
    return store.get_block(bid)["eff_private"]


def test_parent_tag_applies_to_children_and_grandchildren(store, cats):
    v = cats["Quillstream"]
    store.apply_ops(DAY, [up("p", "@Quillstream renewal"), up("c", "child", "p"), up("g", "grandchild", "c"),
                          up("gg", "great grandchild", "g")], "w1")
    assert flags(store, "p") == [(v, False)]
    for bid in ("c", "g", "gg"):
        assert flags(store, bid) == [(v, True)]


def test_heading_tag_applies_to_children(store, cats):
    h = cats["Kestrelware"]
    store.apply_ops(DAY, [up("h", "## @Kestrelware call with Procurement"), up("a", "population basis open", "h"),
                          up("b", "[ ] pull Finance counts", "h", 2.0)], "w1")
    assert cat_ids(store, "a") == [h]
    assert store.get_block("b")["categories"] == [{"id": h, "inherited": True}]
    assert store.radar()["tasks"][0]["categories"] == [h]


def test_explicit_plus_inherited_on_one_block(store, cats):
    v, h, q = cats["Quillstream"], cats["Kestrelware"], cats["Mossgate"]
    store.apply_ops(DAY, [up("h", "## @Quillstream call"), up("a", "compare with @Kestrelware and @Mossgate", "h")], "w1")
    assert flags(store, "a") == [(h, False), (q, False), (v, True)]      # explicit first, then inherited
    store.apply_ops(DAY, [up("b", "@Quillstream again", "h", 2.0)], "w1")
    assert flags(store, "b") == [(v, False)]                             # explicit wins over inherited


def test_unindented_siblings_inherit_nothing(store, cats):
    store.apply_ops(DAY, [up("h", "## @Quillstream call", None, 1.0), up("a", "under it", "h"),
                          up("s", "next top-level line", None, 2.0), up("s1", "its child", "s")], "w1")
    assert cat_ids(store, "a") == [cats["Quillstream"]]
    assert cat_ids(store, "s") == [] and cat_ids(store, "s1") == []


def test_moving_a_block_out_from_under_a_tagged_heading_drops_the_tag(store, cats, changes):
    v = cats["Quillstream"]
    res = store.apply_ops(DAY, [up("h", "## @Quillstream call", None, 1.0), up("a", "note", "h", 1.0),
                                up("a1", "note child", "a")], "w1")
    a = {b["id"]: b for b in res["blocks"]}["a"]
    assert cat_ids(store, "a") == [v]
    changes.clear()
    store.apply_ops(DAY, [up("a", "note", None, 2.0, base=a["updated_at"])], "w1")     # outdent to top level
    assert cat_ids(store, "a") == [] and cat_ids(store, "a1") == []
    assert v in changes[-1].category_ids                                  # the old vendor still refreshes


def test_deleting_a_tagged_parent_leaves_children_untagged(store, cats):
    res = store.apply_ops(DAY, [up("p", "@Quillstream thread"), up("c", "detail", "p")], "w1")
    p = {b["id"]: b for b in res["blocks"]}["p"]
    store.apply_ops(DAY, [{"op": "delete", "id": "p", "base": p["updated_at"]}], "w1")
    assert store.get_block("c")["parent_id"] is None
    assert cat_ids(store, "c") == []


def test_alias_and_possessive_tags_resolve(store, cats):
    store.apply_ops(DAY, [up("a", "@Osprey's renewal"), up("b", "@talmere sizing", None, 2.0)], "w1")
    assert cat_ids(store, "a") == [cats["Quillstream"]]
    assert store.get_block("a")["body"] == "@Quillstream's renewal"         # alias normalized, suffix kept
    assert cat_ids(store, "b") == [cats["Mossgate"]]


def test_unresolved_tag_attaches_when_the_category_is_created(ctx, store, cats):
    store.apply_ops(PAST, [up("a", "@Tessaly renewal call"), up("b", "child", "a")], "w1")
    assert cat_ids(store, "a") == []
    tessaly = categories.create_category(ctx, "tessaly", "vendor")
    assert cat_ids(store, "a") == [tessaly["id"]] and cat_ids(store, "b") == [tessaly["id"]]


def test_private_inherits_to_children_and_back(store):
    res = store.apply_ops(DAY, [up("p", "pricing", private=True), up("c", "child", "p"), up("g", "grandchild", "c"),
                                up("s", "sibling", None, 2.0)], "w1")
    p = {b["id"]: b for b in res["blocks"]}["p"]
    assert eff(store, "p") and eff(store, "c") and eff(store, "g")
    assert not store.get_block("c")["private"]                            # only the flag of p is explicit
    assert not eff(store, "s")
    store.apply_ops(DAY, [up("p", "pricing", private=False, base=p["updated_at"])], "w1")
    assert not eff(store, "p") and not eff(store, "c") and not eff(store, "g")


def test_private_inherits_to_update_blocks_of_a_private_task_and_back(store, cats):
    res = store.apply_ops(PAST, [up("t", "[ ] negotiate discount @Quillstream", private=True)], "w1")
    t = res["blocks"][0]
    upd = store.add_task_update("t")
    assert upd["day"] == DAY and upd["task_ref"] == "t"
    store.apply_ops(DAY, [up("u1", "detail under the update", upd["id"])], "w1")
    assert eff(store, upd["id"]) and eff(store, "u1")
    assert cat_ids(store, upd["id"]) == [cats["Quillstream"]]               # the update takes the task's tags
    store.apply_ops(PAST, [up("t", "[ ] negotiate discount @Quillstream", private=False, base=t["updated_at"])], "w1")
    assert not eff(store, upd["id"]) and not eff(store, "u1")            # back when the task is not private


def test_deleting_an_emptied_private_parent_keeps_its_children_private(store):
    res = store.apply_ops(DAY, [up("h", "## renewal call"), up("p", "internal", "h"), up("c", "cap is 50k", "p")], "w1")
    base = {b["id"]: b["updated_at"] for b in res["blocks"]}
    p = store.apply_ops(DAY, [up("p", "", "h", private=True, base=base["p"])], "w1")["blocks"][0]
    assert eff(store, "c")
    # Backspace on the empty parent: editor.js removeBlock moves the child up, then deletes the parent
    store.apply_ops(DAY, [up("c", "cap is 50k", "h", 1.5, base=base["c"]),
                          {"op": "delete", "id": "p", "base": p["updated_at"]}], "w1")
    assert store.get_block("c")["parent_id"] == "h"
    assert eff(store, "c") and store.get_block("c")["private"] is True


def test_a_server_delete_of_a_private_parent_keeps_its_children_private(store):
    res = store.apply_ops(DAY, [up("h", "## renewal call"), up("p", "internal", "h", private=True),
                                up("c", "cap is 50k", "p"), up("g", "grandchild", "c")], "w1")
    p = {b["id"]: b for b in res["blocks"]}["p"]
    store.apply_ops(DAY, [{"op": "delete", "id": "p", "base": p["updated_at"]}], "w1")
    assert store.get_block("c")["parent_id"] == "h"
    assert eff(store, "c") and eff(store, "g")
    assert store.get_block("g")["private"] is False                       # still private through c


def test_a_delete_under_a_private_grandparent_adds_no_flag(store):
    res = store.apply_ops(DAY, [up("h", "## renewal", private=True), up("p", "internal", "h"),
                                up("c", "cap is 50k", "p")], "w1")
    p = {b["id"]: b for b in res["blocks"]}["p"]
    store.apply_ops(DAY, [{"op": "delete", "id": "p", "base": p["updated_at"]}], "w1")
    assert eff(store, "c") and store.get_block("c")["private"] is False   # private through h already


def test_moving_a_child_out_of_a_live_private_parent_is_allowed(store):
    res = store.apply_ops(DAY, [up("h", "## renewal"), up("p", "internal", "h", private=True),
                                up("c", "public now", "p")], "w1")
    c = {b["id"]: b for b in res["blocks"]}["c"]
    store.apply_ops(DAY, [up("c", "public now", "h", 2.0, base=c["updated_at"])], "w1")   # Shift+Tab
    assert not eff(store, "c")


def test_restored_update_of_a_purged_private_task_stays_private(clock, store):
    clock.set(datetime(2026, 9, 30, 9, 0))
    store.apply_ops("2026-09-30", [up("t", "[ ] private negotiation", private=True)], "w1")
    u = store.add_task_update("t")
    u = store.apply_ops("2026-09-30", [up(u["id"], "they will go to 60k", None, u["position"],
                                          base=u["updated_at"], task_ref="t")], "w1")["blocks"][0]
    clock.set(datetime(2026, 10, 1, 9, 0))
    store.apply_ops("2026-09-30", [{"op": "delete", "id": "t", "base": store.get_block("t")["updated_at"]}], "w1")
    clock.set(datetime(2026, 10, 20, 9, 0))
    store.apply_ops("2026-09-30", [{"op": "delete", "id": u["id"], "base": store.get_block(u["id"])["updated_at"]}],
                    "w1")
    clock.set(datetime(2026, 11, 3, 15, 42))
    assert store.purge_deleted() == 1          # the task (deleted 33 days ago), not the update
    assert store.restore_block(u["id"])["eff_private"] is True


def test_restoring_a_child_of_a_deleted_private_parent_keeps_it_private(store):
    res = store.apply_ops(DAY, [up("h", "## @Quillstream renewal"), up("p", "internal", "h", private=True),
                                up("c1", "budget", "p"), up("c2", "cap is 60k @Quillstream", "p", 2.0)], "w1")
    got = {b["id"]: b for b in res["blocks"]}
    store.apply_ops(DAY, [{"op": "delete", "id": "c2", "base": got["c2"]["updated_at"]}], "w1")   # merged away
    p = store.get_block("p")
    store.apply_ops(DAY, [{"op": "delete", "id": "p", "base": p["updated_at"]}], "w1")
    restored = store.restore_block("c2")
    assert restored["parent_id"] is None and restored["eff_private"] is True


def test_a_child_typed_under_a_deleted_private_parent_stays_private(store):
    res = store.apply_ops(DAY, [up("h", "## renewal"), up("p", "internal", "h", private=True),
                                up("c", "budget", "p")], "w1")
    p = {b["id"]: b for b in res["blocks"]}["p"]
    store.apply_ops(DAY, [{"op": "delete", "id": "p", "base": p["updated_at"]}], "w1")
    store.apply_ops(DAY, [up("n", "budget cap is 50k", "p", 2.0)], "w2")    # window 2 still shows p
    n = store.get_block("n")
    assert n["parent_id"] is None and n["eff_private"] is True


def test_task_private_through_its_parent_reaches_updates(store):
    store.apply_ops(PAST, [up("p", "# Private section", private=True), up("t", "[ ] quiet task", "p")], "w1")
    upd = store.add_task_update("t")
    assert upd["eff_private"] is True


def test_update_blocks_follow_their_task_across_days(store, cats, changes):
    v, h = cats["Quillstream"], cats["Kestrelware"]
    res = store.apply_ops(PAST, [up("h", "## @Quillstream call"), up("t", "[ ] send form", "h")], "w1")
    head = {b["id"]: b for b in res["blocks"]}["h"]
    upd = store.add_task_update("t")
    assert flags(store, upd["id"]) == [(v, True)]
    changes.clear()
    store.apply_ops(PAST, [up("h", "## @Kestrelware call", base=head["updated_at"])], "w1")    # retag on the task's day
    assert flags(store, upd["id"]) == [(h, True)]
    assert DAY in changes[-1].days and {v, h} <= changes[-1].category_ids


def test_task_ref_loops_do_not_hang(store, cats):
    store.apply_ops(DAY, [up("a", "[ ] a @Quillstream", task_ref="b"), up("b", "[ ] b", None, 2.0, task_ref="a"),
                          up("c", "self ref", None, 3.0, task_ref="c")], "w1")
    assert cats["Quillstream"] in cat_ids(store, "b")
    assert store.get_block("c")["task_ref"] is None                       # a block cannot update itself
