"""Help and shortcuts: daybook/help_text.py is the one source of the typing and key rows that HOW_TO_USE.md
in the folder Claude reads (mirror.how_to_text), GET /api/help and the Help and shortcuts dialog (web/js/nav.js) show,
and of the lines on how Claude reads the notes.
"""
from __future__ import annotations

import re

from daybook import config, help_text, mirror

ROWS = {"typing": help_text.TYPING_ROWS, "note_keys": help_text.NOTE_KEY_ROWS, "app_keys": help_text.APP_KEY_ROWS,
        "radar_keys": help_text.RADAR_KEY_ROWS}


def test_how_to_use_and_the_help_route_share_the_rows(ctx, client):
    how = mirror.how_to_text(ctx); data = client.get("/api/help").json()
    assert all(key in how for key, _ in help_text.TYPING_ROWS) and data["typing"] == [list(r) for r in help_text.TYPING_ROWS]
    for name, rows in ROWS.items():
        assert data[name] == [list(r) for r in rows], name
        assert all(f"| {keys} | {what} |" in how for keys, what in rows), name      # each row is a line of a table
    assert data["claude"] == list(help_text.CLAUDE_LINES) and data["without_claude"] == help_text.WITHOUT_CLAUDE


def test_help_says_the_app_works_without_claude(client):
    assert client.get("/api/help").json()["without_claude"].startswith("SAM Daybook works fully without Claude.")


def test_help_says_the_switch_can_leave_private_lines_out(ctx, client):
    """Private lines are in the folder Claude reads unless the switch in Settings, Paths is off, and the
    Help dialog, GET /api/help and HOW_TO_USE.md say so, naming the switch as Settings shows it."""
    assert help_text.PRIVATE_SWITCH == "Private lines for Claude"
    line = ("Private lines are in those copies too, marked (private), unless you turn off Private lines for Claude in "
            "Settings, Paths. They never reach vendor files.")
    assert help_text.CLAUDE_LINES[2] == line and line in client.get("/api/help").json()["claude"]
    how = mirror.how_to_text(ctx)
    assert "To leave them out of this folder, turn off Private lines for Claude in Settings, Paths." in how


def test_the_first_run_card_says_the_same_without_claude_line():
    """views/firstrun.js keeps its own copy of WITHOUT_CLAUDE (the card shows before any request): it reads the same."""
    text = (config.APP_DIR / "web" / "js" / "views" / "firstrun.js").read_text(encoding="utf-8")
    found = re.search(r"export const WITHOUT_CLAUDE = (.*?);\n", text, re.S)
    assert found and "".join(re.findall(r'"([^"]*)"', found.group(1))) == help_text.WITHOUT_CLAUDE


def test_rows_are_pairs_the_dialog_can_show():
    """A row is (keys, what they do), both filled in. Code sits between pairs of backticks (the dialog shows it in a
    code font); key rows name keys only, which the dialog shows as key caps. No exclamation marks (SPEC 14)."""
    for name, rows in ROWS.items():
        assert rows, name
        for row in rows:
            assert len(row) == 2 and all(isinstance(t, str) and t.strip() for t in row), row
            assert all(t.count("`") % 2 == 0 and "!" not in t for t in row), row
            assert name == "typing" or "`" not in row[0], row
    assert all(line.strip() and "!" not in line for line in help_text.CLAUDE_LINES + (help_text.WITHOUT_CLAUDE,))
