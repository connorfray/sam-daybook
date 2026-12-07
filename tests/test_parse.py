from datetime import date

import pytest

from daybook import parse

BASE = date(2026, 11, 3)
CATS = {"quillstream": "Quillstream", "osprey": "Quillstream", "driftline": "DriftLine",
        "cloud suite rollout": "Cloud suite rollout", "b&k": "B&K", "kestrelware": "Kestrelware"}
PEOPLE = {"caleb nwosu": "Caleb Nwosu", "ap": "AP", "priya raman": "Priyanka Raman"}


def cat_lookup(name):
    return CATS.get(" ".join(name.split()).casefold())


def person_lookup(name):
    return PEOPLE.get(" ".join(name.split()).casefold())


def norm(body):
    return parse.normalize_body(body, canonical_category=cat_lookup, canonical_person=person_lookup, base=BASE)


@pytest.mark.parametrize("body,kind,level,status", [
    ("plain note", "bullet", 0, None),
    ("# Title", "heading", 1, None),
    ("### Small", "heading", 3, None),
    ("#### too deep", "bullet", 0, None),
    ("#nospace", "bullet", 0, None),
    ("[ ] open", "task", 0, "open"),
    ("[x] done", "task", 0, "done"),
    ("[X] done", "task", 0, "done"),
    ("[-] dropped", "task", 0, "dropped"),
    ("[ ]no space", "bullet", 0, None),
    ("[] nope", "bullet", 0, None),
    ("", "bullet", 0, None),
])
def test_kinds(body, kind, level, status):
    p = parse.parse_block(body)
    assert (p.kind, p.level, p.status) == (kind, level, status)


def test_category_tokens():
    p = parse.parse_block("## @Driftline call with @[Cloud suite rollout] and @B&K.")
    assert p.category_values() == ["Driftline", "Cloud suite rollout", "B&K"]


def test_email_url_and_code_are_not_tags():
    body = "mail caleb.nwosu@quillstream.example, see https://x.com/@Quillstream and `@Kestrelware` but @Kestrelware counts"
    assert parse.parse_block(body).category_values() == ["Kestrelware"]


def test_wait_and_due_tokens():
    p = parse.parse_block("[ ] send form due:fri, wait:[Caleb Nwosu] Wait:AP")
    assert p.due_value() == "fri"
    assert p.wait_value() == "Caleb Nwosu"
    assert [t.value for t in p.tokens if t.type == "wait"] == ["Caleb Nwosu", "AP"]


def test_due_trailing_punctuation_and_partial():
    assert parse.parse_block("due:11/16.").due_value() == "11/16"
    assert parse.parse_block("due:").due_value() is None
    assert parse.parse_block("overdue:fri").due_value() is None


def test_normalize_body():
    assert norm("[X] call @osprey due:fri wait:[caleb nwosu]") == \
        "[x] call @Quillstream due:2026-11-06 wait:[Caleb Nwosu]"
    assert norm("@driftline sync") == "@DriftLine sync"
    assert norm("@[quillstream] and @[cloud suite rollout]") == "@Quillstream and @[Cloud suite rollout]"
    assert norm("@Unknown stays, wait:Bob") == "@Unknown stays, wait:[Bob]"
    assert norm("due:someday stays") == "due:someday stays"
    assert norm("@Quillstream's quote") == "@Quillstream's quote"
    assert norm("@quillstream's quote") == "@Quillstream's quote"
    assert norm("due:+3 and DUE:tomorrow") == "due:2026-11-06 and due:2026-11-04"


def test_set_task_status_due_wait():
    assert parse.set_task_status("[ ] a", "done") == "[x] a"
    assert parse.set_task_status("[x] a", "open") == "[ ] a"
    assert parse.set_task_status("[ ] a", "dropped") == "[-] a"
    assert parse.set_task_status("a", "open") == "[ ] a"
    assert parse.set_due("[ ] a due:2026-11-06", "2026-11-09") == "[ ] a due:2026-11-09"
    assert parse.set_due("[ ] a", "2026-11-09") == "[ ] a due:2026-11-09"
    assert parse.set_due("[ ] a due:2026-11-06 b", None) == "[ ] a b"
    assert parse.set_wait("[ ] a", "Caleb Nwosu") == "[ ] a wait:[Caleb Nwosu]"
    assert parse.set_wait("[ ] a wait:[AP]", "Caleb Nwosu") == "[ ] a wait:[Caleb Nwosu]"
    assert parse.set_wait("[ ] a wait:[AP]", None) == "[ ] a"
    assert parse.make_task_body("call AP") == "[ ] call AP"
    assert parse.make_task_body("[x] done") == "[x] done"


def test_rewrite_tokens():
    body = "@DriftLine and @[Drift Line Inc] and @driftline's plan, wait:[Priya Raman]"
    assert parse.rewrite_category_tokens(body, ["DriftLine", "Drift Line Inc"], "Driftline") == \
        "@Driftline and @Driftline and @Driftline's plan, wait:[Priya Raman]"
    assert parse.rewrite_wait_tokens(body, "priya raman", "Priyanka Raman").endswith("wait:[Priyanka Raman]")


def test_plain_renderings():
    body = "[ ] Send @Quillstream form to @[Cloud suite rollout] due:2026-11-06 wait:[Caleb Nwosu]"
    assert parse.display_text(body) == "Send Quillstream form to Cloud suite rollout"
    s = parse.search_text(body)
    assert "Caleb Nwosu" in s and "2026-11-06" in s and "Nov 6, 2026" in s and "[" not in s
    fp = parse.file_parts(body)
    assert fp.text == "Send @Quillstream form to @[Cloud suite rollout]"
    assert fp.due == "2026-11-06" and fp.wait == "Caleb Nwosu"
    assert parse.file_suffix(fp.due, fp.wait, "opened Oct 28, 2026") == \
        " (due Nov 6, 2026; waiting on Caleb Nwosu; opened Oct 28, 2026)"
    assert parse.file_suffix() == ""


def test_file_parts_scrubs_em_dash_and_keeps_unparsed_due():
    fp = parse.file_parts("Quote " + chr(0x2014) + " 3% uplift due:someday")
    assert fp.text == "Quote, 3% uplift due:someday"
    assert fp.due is None


def test_format_tokens():
    assert parse.format_category_token("Quillstream") == "@Quillstream"
    assert parse.format_category_token("Emberwick - Hosting") == "@[Emberwick - Hosting]"
    assert parse.format_category_token("B&K") == "@B&K"
    assert parse.format_wait_token("AP") == "wait:[AP]"
    assert parse.valid_name("Quillstream") and not parse.valid_name("a[b]") and not parse.valid_name("  ")
