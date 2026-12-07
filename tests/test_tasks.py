"""Tasks: lifecycle, open-as-of-day, radar, due and waiting fields, updates (SPEC 5, 7.2)."""
from __future__ import annotations

from datetime import datetime

import pytest

from daybook import categories, dates

DAY = "2026-11-03"          # the clock fixture's today (a Tuesday)
PAST = "2026-10-20"


def up(bid, body, parent=None, pos=1.0, base=None, **fields):
    block = {"id": bid, "parent_id": parent, "position": pos, "body": body, "private": False,
             "collapsed": False, "task_ref": None, "conflict_of": None}
    block.update(fields)
    return {"op": "upsert", "base": base, "block": block}


def edit(store, bid, body):
    """Save a new body the way the editor does (current base, same window)."""
    b = store.get_block(bid)
    return store.apply_ops(b["day"], [up(bid, body, b["parent_id"], b["position"], base=b["updated_at"])], "w1")


def task(store, bid):
    return store.get_block(bid)["task"]


def add_person(ctx, name):
    now = dates.now_iso()
    with ctx.db.tx() as c:
        return c.execute("INSERT INTO people(name, created_at, updated_at) VALUES(?,?,?)", (name, now, now)).lastrowid


@pytest.fixture
def changes(ctx):
    got = []
    ctx.events.subscribe(got.append)
    return got


def test_closing_a_past_day_task_uses_the_real_today(store):
    store.apply_ops(PAST, [up("t", "[ ] send revised form")], "w1")
    assert task(store, "t")["opened_on"] == PAST and task(store, "t")["closed_on"] is None
    edit(store, "t", "[x] send revised form")
    assert task(store, "t")["status"] == "done"
    assert task(store, "t")["closed_on"] == DAY                 # the real date, not the note's day


def test_reopen_clears_and_done_to_dropped_keeps_closed_on(clock, store):
    store.apply_ops(PAST, [up("t", "[ ] call AP")], "w1")
    store.set_task_status("t", "done")
    assert task(store, "t")["closed_on"] == DAY
    clock.advance(days=2)
    store.set_task_status("t", "dropped")
    assert task(store, "t")["status"] == "dropped" and task(store, "t")["closed_on"] == DAY
    store.set_task_status("t", "done")
    assert task(store, "t")["closed_on"] == DAY
    store.set_task_status("t", "open")
    assert task(store, "t")["closed_on"] is None
    store.set_task_status("t", "dropped")
    assert task(store, "t")["closed_on"] == "2026-11-05"
    assert store.get_block("t")["body"] == "[-] call AP"


def test_task_created_already_closed(store):
    store.apply_ops(PAST, [up("a", "[x] done before I wrote it down")], "w1")
    store.apply_ops("2026-11-10", [up("b", "[-] dropped on a future note")], "w1")
    assert task(store, "a")["closed_on"] == PAST                 # min(block day, today)
    assert task(store, "b")["closed_on"] == DAY


def test_removing_the_prefix_deletes_the_row(store, changes):
    store.apply_ops(DAY, [up("t", "[ ] maybe a task")], "w1")
    changes.clear()
    edit(store, "t", "maybe a task")
    assert task(store, "t") is None and store.get_block("t")["kind"] == "bullet"
    assert store.radar()["tasks"] == []
    assert changes[-1].tasks is True
    edit(store, "t", "# maybe a task")
    assert store.get_block("t")["kind"] == "heading"


def test_opened_on_stays_the_note_day(clock, store):
    store.apply_ops(PAST, [up("t", "[ ] first draft")], "w1")
    clock.advance(days=3)
    edit(store, "t", "[ ] second draft")
    assert task(store, "t")["opened_on"] == PAST


def test_due_field_takes_the_first_iso_due_token(store):
    store.apply_ops(DAY, [up("a", "[ ] a due:2026-11-20"), up("b", "[ ] b due:someday", None, 2.0),
                          up("c", "[ ] c due:someday due:2026-11-20", None, 3.0),
                          up("d", "[ ] d due:fri", None, 4.0)], "w1")
    assert task(store, "a")["due"] == "2026-11-20"
    assert task(store, "b")["due"] is None
    assert task(store, "c")["due"] is None
    assert task(store, "d")["due"] == "2026-11-06"
    assert store.get_block("d")["body"] == "[ ] d due:2026-11-06"


def test_waiting_fields_and_waiting_since(clock, ctx, store):
    caleb = add_person(ctx, "Caleb Nwosu")
    store.apply_ops(DAY, [up("t", "[ ] send form wait:[caleb nwosu]")], "w1")
    t = task(store, "t")
    assert store.get_block("t")["body"] == "[ ] send form wait:[Caleb Nwosu]"
    assert (t["waiting_name"], t["waiting_on"], t["waiting_since"]) == ("Caleb Nwosu", caleb, DAY)
    clock.advance(days=2)
    edit(store, "t", "[ ] send revised form wait:[Caleb Nwosu]")
    assert task(store, "t")["waiting_since"] == DAY               # same wait, same since
    clock.advance(days=1)
    edit(store, "t", "[ ] send revised form wait:[AP]")
    t = task(store, "t")
    assert (t["waiting_name"], t["waiting_on"], t["waiting_since"]) == ("AP", None, "2026-11-06")
    edit(store, "t", "[ ] send revised form wait:[ap]")            # a case change is not a new wait
    assert task(store, "t")["waiting_since"] == "2026-11-06"
    ap = add_person(ctx, "AP")
    store.relink_waiting()
    assert task(store, "t")["waiting_on"] == ap
    edit(store, "t", "[ ] send revised form")
    t = task(store, "t")
    assert (t["waiting_name"], t["waiting_on"], t["waiting_since"]) == (None, None, None)


def test_rewrite_wait_tokens_keeps_waiting_since(clock, ctx, store):
    add_person(ctx, "Priya Raman")
    store.apply_ops(DAY, [up("t", "[ ] sign wait:[Priya Raman]"), up("n", "talked to wait:[priya raman]", None, 2.0)],
                    "w1")
    clock.advance(days=4)
    with ctx.db.tx() as c:
        c.execute("UPDATE people SET name='Priyanka Raman' WHERE name='Priya Raman'")
    days = store.rewrite_wait_tokens("Priya Raman", "Priyanka Raman")
    assert days == {DAY}
    assert store.get_block("t")["body"] == "[ ] sign wait:[Priyanka Raman]"
    assert store.get_block("n")["body"] == "talked to wait:[Priyanka Raman]"
    t = task(store, "t")
    assert t["waiting_name"] == "Priyanka Raman" and t["waiting_since"] == DAY


def test_open_as_of_day_with_the_clock_moving(clock, store):
    clock.set(datetime(2026, 11, 1, 9, 0))
    store.apply_ops("2026-11-01", [up("a", "[ ] task A")], "w1")
    clock.set(datetime(2026, 11, 2, 9, 0))
    store.apply_ops("2026-11-02", [up("b", "[ ] task B")], "w1")
    clock.set(datetime(2026, 11, 3, 9, 0))
    store.set_task_status("a", "done")
    clock.set(datetime(2026, 11, 4, 9, 0))
    store.set_task_status("b", "dropped")

    def ids(day):
        return [t["id"] for t in store.open_tasks_as_of(day)]
    assert ids("2026-10-31") == []
    assert ids("2026-11-01") == ["a"]
    assert ids("2026-11-02") == ["a", "b"]
    assert ids("2026-11-03") == ["b"]                            # closed on Nov 3: not open at end of Nov 3
    assert ids("2026-11-04") == []
    past = store.radar("2026-11-02")
    assert past["is_now"] is False and past["as_of"] == "2026-11-02" and past["today"] == "2026-11-04"
    assert [t["id"] for t in past["tasks"]] == ["a", "b"]
    assert [t["age_days"] for t in past["tasks"]] == [1, 0]      # ages count to the as-of day
    assert past["counts"]["open"] == 2 and store.counts("2026-11-02")["open"] == 2
    assert store.radar()["tasks"] == [] and store.radar()["is_now"] is True
    assert [t["id"] for t in store.tasks_closed_on("2026-11-03")] == ["a"]
    assert [t["id"] for t in store.tasks_opened_on("2026-11-02")] == ["b"]
    clock.set(datetime(2026, 11, 5, 9, 0))
    store.set_task_status("a", "open")                           # reopening clears closed_on
    assert ids("2026-11-03") == ["a", "b"]
    assert [t["id"] for t in store.radar()["tasks"]] == ["a"]


def test_radar_order_and_counts(store):
    store.apply_ops("2026-10-30", [up("old", "[ ] no date, opened earlier")], "w1")
    store.apply_ops(DAY, [
        up("t1", "[ ] overdue due:2026-11-01", None, 1.0),
        up("t2", "[ ] due today due:2026-11-03", None, 2.0),
        up("t3", "[ ] this week due:2026-11-05", None, 3.0),
        up("t4", "[ ] later due:2026-11-20", None, 4.0),
        up("t5", "[ ] no date", None, 5.0),
        up("t6", "[ ] late and waiting due:2026-10-30 wait:[AP]", None, 6.0),
        up("t7", "[ ] waiting, due soon due:2026-11-04 wait:[AP]", None, 7.0),
        up("t8", "[x] finished due:2026-11-01", None, 8.0),
    ], "w1")
    radar = store.radar()
    assert [t["id"] for t in radar["tasks"]] == ["t6", "t1", "t2", "t7", "t3", "t4", "old", "t5"]
    assert radar["counts"] == {"open": 8, "overdue": 2, "waiting": 2, "today": 1, "next7": 1}
    assert store.counts() == radar["counts"]
    first = radar["tasks"][0]
    assert set(first) == {"id", "day", "body", "text", "status", "due", "waiting_on", "waiting_name",
                          "waiting_since", "opened_on", "closed_on", "categories", "eff_private",
                          "age_days", "updates", "parent_task", "ancestors", "outline"}
    assert first["parent_task"] is None and first["ancestors"] == [] and first["outline"] == [6.0]
    assert first["text"] == "late and waiting"
    assert {t["id"]: t["age_days"] for t in radar["tasks"]}["old"] == 4


def test_radar_lists_the_tasks_closed_on_its_day(clock, store):
    """F1: "closed" lists the tasks closed on the reference day (as_of, or today in Now mode):
    done and dropped, private included, newest first, ages counted to that day. A task reopened
    since, or whose block was deleted, is not listed. The key is always there."""
    clock.set(datetime(2026, 10, 30, 9, 0))
    store.apply_ops("2026-10-30", [up("a", "[ ] send the form"), up("b", "[ ] call AP", None, 2.0),
                                   up("c", "[ ] reopened later", None, 3.0), up("d", "[ ] deleted later", None, 4.0),
                                   up("e", "[ ] closed today", None, 5.0),
                                   up("p", "[ ] private ask", None, 6.0, private=True)], "w1")
    assert store.radar("2026-10-30")["closed"] == []
    for hour, bid, status in ((9, "a", "done"), (10, "c", "done"), (11, "b", "dropped"), (12, "d", "done"),
                              (13, "p", "done")):
        clock.set(datetime(2026, 11, 2, hour, 0))
        store.set_task_status(bid, status)
    clock.set(datetime(2026, 11, 3, 15, 42))
    store.set_task_status("c", "open")                                  # reopened: closed_on cleared
    d = store.get_block("d")
    store.apply_ops("2026-10-30", [{"op": "delete", "id": "d", "base": d["updated_at"]}], "w1")
    store.set_task_status("e", "done")

    past = store.radar("2026-11-02")
    assert [t["id"] for t in past["closed"]] == ["p", "b", "a"]          # newest first
    assert [t["status"] for t in past["closed"]] == ["done", "dropped", "done"]
    assert {t["closed_on"] for t in past["closed"]} == {"2026-11-02"}
    assert past["closed"][0]["eff_private"] is True and past["closed"][2]["age_days"] == 3
    assert set(past["closed"][0]) == set(past["tasks"][0])              # the Task shape
    assert [t["id"] for t in past["tasks"]] == ["c", "e"]               # open as of Nov 2, as before
    now = store.radar()
    assert [(t["id"], t["age_days"]) for t in now["closed"]] == [("e", 4)]
    assert "e" not in [t["id"] for t in now["tasks"]]
    assert store.radar("2026-11-01")["closed"] == [] and store.radar("2026-10-20")["closed"] == []


def test_set_task_due_and_waiting(ctx, store):
    add_person(ctx, "Caleb Nwosu")
    store.apply_ops(DAY, [up("t", "[ ] send form")], "w1")
    b = store.set_task_due("t", "2026-11-16")
    assert b["body"] == "[ ] send form due:2026-11-16" and b["task"]["due"] == "2026-11-16"
    b = store.set_task_waiting("t", "caleb nwosu")
    assert b["body"] == "[ ] send form due:2026-11-16 wait:[Caleb Nwosu]"
    assert b["task"]["waiting_name"] == "Caleb Nwosu"
    b = store.set_task_due("t", None)
    assert b["body"] == "[ ] send form wait:[Caleb Nwosu]" and b["task"]["due"] is None
    b = store.set_task_waiting("t", None)
    assert b["body"] == "[ ] send form" and b["task"]["waiting_name"] is None
    with pytest.raises(ValueError):
        store.set_task_due("t", "11/16")
    with pytest.raises(ValueError):
        store.set_task_status("t", "finished")
    with pytest.raises(ValueError):
        store.set_task_waiting("t", "bad [name]")
    with pytest.raises(LookupError):
        store.set_task_status("nobody", "done")


def test_status_change_from_another_window_does_not_conflict(store):
    store.apply_ops(DAY, [up("t", "[ ] a task")], "window-a")
    res = store.set_task_status("t", "done", client_id="window-b")
    assert res["body"] == "[x] a task"
    assert store.get_day(DAY)["blocks"][0]["id"] == "t" and len(store.get_day(DAY)["blocks"]) == 1


def test_add_task_update_and_task_detail(clock, ctx, store):
    categories.first_run(ctx)
    store.apply_ops(PAST, [up("h", "## @Kestrelware call"), up("t", "[ ] pull Finance counts", "h")], "w1")
    store.apply_ops(DAY, [up("x", "already here", None, 4.0)], "w1")
    u1 = store.add_task_update("t")
    assert (u1["day"], u1["parent_id"], u1["position"], u1["body"]) == (DAY, None, 5.0, "")
    assert u1["task_ref"] == "t" and u1["ref_task"] == {"id": "t", "day": PAST, "text": "pull Finance counts",
                                                        "status": "open"}
    kestrelware = store.category_id_for("Kestrelware")
    assert u1["categories"] == [{"id": kestrelware, "inherited": True}]
    store.apply_ops(DAY, [up(u1["id"], "counts requested", None, 5.0, base=u1["updated_at"], task_ref="t"),
                          up("u1c", "from IR", u1["id"])], "w1")
    clock.advance(days=1)
    u2 = store.add_task_update("t")
    assert u2["day"] == "2026-11-04" and u2["position"] == 1.0
    detail = store.task_detail("t")
    assert detail["task"]["id"] == "t" and detail["task"]["updates"] == 2
    assert detail["block"]["id"] == "t"
    assert [g["day"] for g in detail["updates"]] == ["2026-11-04", DAY]          # newest day first
    entry = detail["updates"][1]["entries"][0]
    assert entry["block"]["id"] == u1["id"] and entry["children"][0]["block"]["id"] == "u1c"
    with pytest.raises(LookupError):
        store.task_detail("h")                                                     # not a task
    with pytest.raises(LookupError):
        store.add_task_update("nobody")


def test_change_history_days_for_task_dates(store, changes):
    store.apply_ops("2026-10-28", [up("n", "note")], "w1")
    store.apply_ops("2026-10-29", [up("m", "note")], "w1")
    store.apply_ops(DAY, [up("d", "today")], "w1")
    changes.clear()
    store.apply_ops("2026-10-29", [up("t", "[ ] new task", None, 2.0)], "w1")
    assert changes[-1].tasks is True
    assert changes[-1].history_days == {"2026-10-29", DAY}
    store.set_task_status("t", "done")
    assert changes[-1].history_days == {DAY}
    changes.clear()
    edit(store, "n", "note edited")
    assert changes[-1].tasks is False and changes[-1].history_days == set()


def test_deleted_task_leaves_the_radar_and_restore_brings_it_back(store, changes):
    store.apply_ops(PAST, [up("t", "[ ] fragile task"), up("n", "a note that stays", None, 2.0)], "w1")
    store.apply_ops(DAY, [up("d", "today")], "w1")
    t = store.get_block("t")
    changes.clear()
    store.apply_ops(PAST, [{"op": "delete", "id": "t", "base": t["updated_at"]}], "w1")
    assert store.radar()["tasks"] == [] and store.open_tasks_as_of("2026-10-25") == []
    assert changes[-1].tasks is True and changes[-1].history_days == {PAST, DAY}
    store.restore_block("t")
    radar = store.radar()["tasks"]
    assert [x["id"] for x in radar] == ["t"] and radar[0]["opened_on"] == PAST


def test_tasks_where_helper(store):
    store.apply_ops(DAY, [up("a", "[ ] one due:2026-11-04"), up("b", "[x] two", None, 2.0)], "w1")
    done = store.tasks_where("t.status = ?", ("done",))
    assert [t["id"] for t in done] == ["b"]
    newest = store.tasks_where("1", order="b.position DESC")
    assert [t["id"] for t in newest] == ["b", "a"]


def check_path(store, t):
    """What every Task keeps: its last ancestor is its parent_task (no ancestors exactly when it has no parent),
    and its outline holds a position per ancestor at least and ends with its own position."""
    anc, outline = t["ancestors"], t["outline"]
    assert all(set(a) == {"id", "text", "status", "closed_on"} for a in anc), anc
    assert t["parent_task"] == ({"id": anc[-1]["id"], "text": anc[-1]["text"]} if anc else None), t
    assert all(isinstance(p, float) for p in outline) and len(outline) > len(anc), t
    assert outline[-1] == store.get_block(t["id"])["position"], t


def parents(store):
    """Every task's parent_task, by task id (open and closed, from the Task objects), each checked
    against its ancestors and outline."""
    tasks = store.tasks_where("1")
    for t in tasks:
        check_path(store, t)
    return {t["id"]: t["parent_task"] for t in tasks}


def paths(store):
    """Every task's (ancestor ids, outline), by task id, each checked like parents() does."""
    tasks = store.tasks_where("1")
    for t in tasks:
        check_path(store, t)
    return {t["id"]: ([a["id"] for a in t["ancestors"]], t["outline"]) for t in tasks}


def test_parent_task_is_the_nearest_task_ancestor(ctx, store):
    """A subtask is a task nested under a task: parent_task names the nearest ancestor block that is a live
    task (any status), with its display text; bullets and headings between them are skipped; top-level tasks
    and tasks under no task get null."""
    categories.first_run(ctx)
    store.apply_ops(DAY, [
        up("p", "[ ] Plan the @Quillstream counter due:2026-11-20 wait:[Caleb Nwosu]"),
        up("pb", "pricing notes", "p"),
        up("c1", "[ ] Ask for the 3-year quote", "pb"),                 # a bullet between: still p
        up("c2", "[x] Pull last year's invoice", "p", 2.0),            # closed subtasks keep their parent
        up("g", "[ ] Compare with @Kestrelware", "c1"),                      # nearest task ancestor: c1, not p
        up("h", "## Pricing", None, 2.0),
        up("hc", "[ ] Under a heading only", "h"),
        up("d", "[x] A done parent", None, 3.0),
        up("dc", "[ ] Child of a done task", "d"),
        up("s", "[ ] Standalone", None, 4.0),
    ], "w1")
    got = parents(store)
    assert got["p"] is None and got["s"] is None and got["d"] is None
    assert got["hc"] is None                                            # a heading is not a task
    assert got["c1"] == {"id": "p", "text": "Plan the Quillstream counter"}   # display text: tag as name, no due or wait
    assert got["c2"] == {"id": "p", "text": "Plan the Quillstream counter"}
    assert got["g"] == {"id": "c1", "text": "Ask for the 3-year quote"}
    assert got["dc"] == {"id": "d", "text": "A done parent"}           # any status
    radar = {t["id"]: t for t in store.radar()["tasks"]}
    assert radar["g"]["parent_task"]["id"] == "c1" and radar["p"]["parent_task"] is None
    assert store.task_detail("g")["task"]["parent_task"] == {"id": "c1", "text": "Ask for the 3-year quote"}
    # the parent's text follows its edits; a parent that stops being a task is no parent
    edit(store, "c1", "[ ] Ask Caleb for the 3-year quote")
    assert parents(store)["g"] == {"id": "c1", "text": "Ask Caleb for the 3-year quote"}
    edit(store, "c1", "Ask Caleb for the 3-year quote")
    assert parents(store)["g"] == {"id": "p", "text": "Plan the Quillstream counter"}
    assert "c1" not in parents(store)
    # tasks on another day never take a parent from this one
    store.apply_ops(PAST, [up("o", "[ ] On another day")], "w1")
    assert parents(store)["o"] is None


def test_parent_task_ignores_deleted_ancestors(ctx, store):
    """A deleted block is no parent: deleting a parent task moves its children up (store delete), so they take
    the next task above, or none; a block left pointing at a deleted parent stops the walk there."""
    store.apply_ops(DAY, [
        up("top", "[ ] Renewal plan"),
        up("mid", "[ ] Pricing", "top"),
        up("leaf", "[ ] Ask for the quote", "mid"),
        up("solo", "[ ] Solo parent", None, 2.0),
        up("kid", "[ ] Solo child", "solo"),
    ], "w1")
    assert parents(store)["leaf"]["id"] == "mid"
    mid = store.get_block("mid")
    store.apply_ops(DAY, [{"op": "delete", "id": "mid", "base": mid["updated_at"]}], "w1")
    assert store.get_block("leaf")["parent_id"] == "top"
    assert parents(store)["leaf"] == {"id": "top", "text": "Renewal plan"}
    solo = store.get_block("solo")
    store.apply_ops(DAY, [{"op": "delete", "id": "solo", "base": solo["updated_at"]}], "w1")
    assert store.get_block("kid")["parent_id"] is None and parents(store)["kid"] is None
    # a live block whose stored parent is a deleted task (left over from an older copy): no parent
    with ctx.db.tx() as c:
        c.execute("UPDATE blocks SET parent_id='solo' WHERE id='kid'")
    assert parents(store)["kid"] is None
    with ctx.db.tx() as c:
        c.execute("UPDATE blocks SET parent_id='mid' WHERE id='leaf'")   # deleted, though its own parent is a task
    assert parents(store)["leaf"] is None


def test_parent_task_through_the_api(client, store):
    store.apply_ops(DAY, [up("p", "[ ] Plan the counter"), up("c", "[ ] Ask for the quote", "p")], "w1")
    radar = {t["id"]: t for t in client.get("/api/radar").json()["tasks"]}
    assert radar["c"]["parent_task"] == {"id": "p", "text": "Plan the counter"}
    assert radar["p"]["parent_task"] is None
    detail = client.get("/api/tasks/c").json()
    assert detail["task"]["parent_task"] == {"id": "p", "text": "Plan the counter"}


def test_ancestors_and_outline_follow_the_note(store):
    """The Radar's By task view nests tasks under their top-level task with two fields on every Task.
    ancestors: every live task above it in its note, top first, with its task state now (any status); the last
    is parent_task. outline: the position of every block on the way up (bullets and headings too), ending with
    the task's own, so sorting a day's tasks by outline gives the note's order."""
    store.apply_ops(DAY, [
        up("solo", "[ ] Standalone", None, 1.0),
        up("top", "[ ] Plan the renewal due:2026-11-20", None, 2.0),
        up("side", "[ ] Check the cap", "top", 1.0),
        up("pb", "pricing notes", "top", 3.0),                          # a plain bullet between two levels
        up("mid", "[x] Get the quotes", "pb", 0.5),                      # a closed task in the middle
        up("hd", "## Follow up", "mid", 1.0),                            # a heading between two levels
        up("leaf", "[ ] Ask for the 3-year quote", "hd", 4.0),
        up("leaf2", "[ ] Compare with last year", "mid", 2.0),
        up("n", "a plain note", None, 3.0),
        up("under", "[ ] Under a bullet only", "n", 7.0),
    ], "w1")
    top = {"id": "top", "text": "Plan the renewal", "status": "open", "closed_on": None}   # display text
    mid = {"id": "mid", "text": "Get the quotes", "status": "done", "closed_on": DAY}
    got = {t["id"]: t for t in store.tasks_where("1")}
    for t in got.values():
        check_path(store, t)
    assert (got["solo"]["ancestors"], got["solo"]["outline"]) == ([], [1.0])            # top-level tasks
    assert (got["top"]["ancestors"], got["top"]["outline"]) == ([], [2.0])
    assert (got["side"]["ancestors"], got["side"]["outline"]) == ([top], [2.0, 1.0])
    assert (got["mid"]["ancestors"], got["mid"]["outline"]) == ([top], [2.0, 3.0, 0.5])
    assert (got["leaf"]["ancestors"], got["leaf"]["outline"]) == ([top, mid], [2.0, 3.0, 0.5, 1.0, 4.0])
    assert (got["leaf2"]["ancestors"], got["leaf2"]["outline"]) == ([top, mid], [2.0, 3.0, 0.5, 2.0])
    assert (got["under"]["ancestors"], got["under"]["outline"]) == ([], [3.0, 7.0])      # no task above it
    assert got["leaf"]["parent_task"] == {"id": "mid", "text": "Get the quotes"}         # a closed parent counts
    note = [b["id"] for b in store.get_day(DAY)["blocks"] if b["kind"] == "task"]        # the note's order
    assert note == ["solo", "top", "side", "mid", "leaf", "leaf2", "under"]
    assert [t["id"] for t in sorted(got.values(), key=lambda t: t["outline"])] == note
    # an ancestor's text and state are read now: edits and a reopen show in the tasks under it
    store.set_task_status("mid", "open")
    edit(store, "top", "[ ] Plan the Quillstream renewal")
    leaf = store.tasks_where("t.block_id = ?", ("leaf",))[0]
    assert leaf["ancestors"] == [dict(top, text="Plan the Quillstream renewal"), dict(mid, status="open", closed_on=None)]
    # each Task of one list has its own entries: changing one never changes another
    both = {t["id"]: t for t in store.tasks_where("1")}
    both["side"]["ancestors"][0]["text"] = "changed"
    assert both["leaf2"]["ancestors"][0]["text"] == "Plan the Quillstream renewal"


def test_a_deleted_missing_or_other_day_ancestor_ends_the_walk(ctx, store):
    """The walk is parent_task's: a deleted, missing, or other-day block above a task ends it, and neither the
    ancestors nor the outline hold that block or anything above it (the note shows the block at the top level
    from there). Deleting a block the usual way moves its children up, so they keep the tasks above it."""
    store.apply_ops(PAST, [up("old", "[ ] On another day", None, 5.0)], "w1")
    store.apply_ops(DAY, [
        up("top", "[ ] Renewal plan", None, 1.0),
        up("mid", "[ ] Pricing", "top", 2.0),
        up("b", "quote notes", "mid", 3.0),
        up("leaf", "[ ] Ask for the quote", "b", 4.0),
        up("x", "[ ] Moved here from an older copy", None, 6.0),
        up("y", "[ ] Its subtask", "x", 1.5),
    ], "w1")
    assert paths(store)["leaf"] == (["top", "mid"], [1.0, 2.0, 3.0, 4.0])
    mid = store.get_block("mid")
    store.apply_ops(DAY, [{"op": "delete", "id": "mid", "base": mid["updated_at"]}], "w1")
    b = store.get_block("b")
    assert b["parent_id"] == "top"                                       # moved up, after where mid was
    assert paths(store)["leaf"] == (["top"], [1.0, b["position"], 4.0])
    # a live block left pointing at the deleted task: the walk ends there, though top is above it
    with ctx.db.tx() as c:
        c.execute("UPDATE blocks SET parent_id='mid' WHERE id='b'")
    assert paths(store)["leaf"] == ([], [b["position"], 4.0])
    assert parents(store)["leaf"] is None
    # a parent on another day ends the walk too, even when it is a task; one that is gone as well
    with ctx.db.tx() as c:
        c.execute("UPDATE blocks SET parent_id='old' WHERE id='x'")
    got = paths(store)
    assert got["x"] == ([], [6.0]) and got["y"] == (["x"], [6.0, 1.5]) and got["old"] == ([], [5.0])
    with ctx.db.tx() as c:
        c.execute("UPDATE blocks SET parent_id='nowhere' WHERE id='top'")
    assert paths(store)["top"] == ([], [1.0])


def test_a_parent_cycle_ends_the_walk(ctx, store):
    """Saves never write a parent cycle (_fix_parent breaks one), but hand-edited data can hold one. A block already
    on the walk, the task's own included, ends it: no task is its own parent or ancestor, no block counts twice, and
    a task on the way keeps its place (the last task reached before the walk comes back is the parent)."""
    store.apply_ops(DAY, [
        up("t", "[ ] Plan the renewal", None, 1.0),
        up("b", "pricing notes", "t", 2.0),
        up("s", "[ ] Its own parent", None, 3.0),
        up("p", "[ ] Get the quotes", None, 4.0),
        up("n", "quote notes", "p", 5.0),
        up("q", "[ ] Ask for the 3-year quote", "n", 6.0),
    ], "w1")
    with ctx.db.tx() as c:
        c.execute("UPDATE blocks SET parent_id='b' WHERE id='t'")       # t -> b -> t
        c.execute("UPDATE blocks SET parent_id='s' WHERE id='s'")       # s -> s
        c.execute("UPDATE blocks SET parent_id='q' WHERE id='p'")       # q -> n -> p -> q: a task on the way
    got = paths(store)
    assert got["t"] == ([], [2.0, 1.0]) and got["s"] == ([], [3.0])
    assert got["q"] == (["p"], [4.0, 5.0, 6.0]) and got["p"] == (["q"], [5.0, 6.0, 4.0])
    assert parents(store)["q"] == {"id": "p", "text": "Get the quotes"}
    for tid in ("t", "s"):
        detail = store.task_detail(tid)["task"]
        assert (detail["parent_task"], detail["ancestors"]) == (None, []), detail
    radar = {t["id"]: t for t in store.radar()["tasks"]}
    assert (radar["t"]["ancestors"], radar["t"]["outline"]) == ([], [2.0, 1.0])


def test_radar_and_task_detail_carry_ancestors_and_outline(clock, store):
    """The radar, now and as of a past day (open tasks and the ones closed that day), and the task detail carry
    the same ancestors and outline as every other task list. An ancestor's status is its state now, also as of
    a past day: the view applies the as-of rules."""
    clock.set(datetime(2026, 10, 30, 9, 0))
    store.apply_ops("2026-10-30", [up("p", "[ ] Plan the counter"), up("pn", "pricing notes", "p", 2.0),
                                   up("c", "[ ] Ask for the quote", "pn", 1.0),
                                   up("d", "[ ] Pull the invoice", "p", 3.0)], "w1")
    clock.set(datetime(2026, 11, 2, 10, 0))
    store.set_task_status("p", "done")
    clock.set(datetime(2026, 11, 3, 15, 42))
    store.set_task_status("d", "dropped")
    plan = {"id": "p", "text": "Plan the counter", "status": "done", "closed_on": "2026-11-02"}
    every = {t["id"]: (t["ancestors"], t["outline"]) for t in store.tasks_where("1")}
    assert every == {"p": ([], [1.0]), "c": ([plan], [1.0, 2.0, 1.0]), "d": ([plan], [1.0, 3.0])}

    def fields(tasks):
        return {t["id"]: (t["ancestors"], t["outline"]) for t in tasks}
    now = store.radar()
    assert fields(now["tasks"]) == {"c": every["c"]} and fields(now["closed"]) == {"d": every["d"]}
    past = store.radar("2026-10-31")
    assert past["is_now"] is False and fields(past["tasks"]) == every    # all three open at the end of Oct 31
    assert fields(store.radar("2026-11-02")["closed"]) == {"p": every["p"]}
    detail = store.task_detail("c")["task"]
    assert (detail["ancestors"], detail["outline"]) == every["c"]


def test_ancestors_and_outline_through_the_api(client, store):
    store.apply_ops(PAST, [up("p", "[ ] Plan the counter"), up("n", "pricing notes", "p", 2.0),
                           up("c", "[ ] Ask for the quote", "n", 3.0)], "w1")
    plan = {"id": "p", "text": "Plan the counter", "status": "open", "closed_on": None}
    want = {"p": ([], [1.0]), "c": ([plan], [1.0, 2.0, 3.0])}
    for params, is_now in (({}, True), ({"as_of": "2026-10-25"}, False)):
        radar = client.get("/api/radar", params=params).json()
        assert radar["is_now"] is is_now
        assert {t["id"]: (t["ancestors"], t["outline"]) for t in radar["tasks"]} == want
    task = client.get("/api/tasks/c").json()["task"]
    assert (task["ancestors"], task["outline"]) == want["c"]
