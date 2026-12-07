"""Help that HOW_TO_USE.md in the folder Claude reads (mirror.how_to_text), GET /api/help (help_payload) and the Help
and shortcuts dialog (web/js/nav.js) share, so the three never disagree.

A row is (keys, what they do). Text between backticks is typed as shown: Markdown shows it as code, and the dialog in a
code font. A key row names keys only, with ", " between keys that share the row; the dialog shows each as a key cap.

    TYPING_ROWS      what to type in a note: tags, tasks, due dates, waiting on, headings
    NOTE_KEY_ROWS    keys in a note (editor.js: onKeyDown while typing in a line, onRowKeyDown on a line)
    APP_KEY_ROWS     keys anywhere (main.js onGlobalKey; Ctrl+Z runs the newest toast's Undo outside a text field, and
                     Esc closes the topmost popup, ui.js)
    RADAR_KEY_ROWS   keys on a task in the Radar (radar.js onRowKey)
    WITHOUT_CLAUDE   the app needs no Claude (the first-run card, views/firstrun.js, shows the same sentence)
    CLAUDE_LINES     how Claude reads the notes, after WITHOUT_CLAUDE
    PRIVATE_SWITCH   the switch for private lines in Settings, Paths (views/settings.js shows the same label), as
                     CLAUDE_LINES, HOW_TO_USE.md and README.md name it
"""
from __future__ import annotations

from typing import Any, Dict, List, Tuple

Rows = Tuple[Tuple[str, str], ...]

TYPING_ROWS: Rows = (
    ("`@Quillstream` or `@[Team meetings]`", "Tags the line and everything indented under it"),
    ("`[ ] ` at the start of a line, or Ctrl+Enter", "Makes a task; `[x] ` is done, `[-] ` is dropped"),
    ("`due:fri`, `due:11/16`, `due:tomorrow`, `due:+3`", "Due date, saved as `due:2026-11-16`"),
    ("`wait:[Pat Lee]`", "Waiting on a person or team"),
    ("`# `, `## `, `### `", "Heading; lines typed under it belong to it"),
)

NOTE_KEY_ROWS: Rows = (
    ("Ctrl+Enter", "Make a task; bullets indented under it become its subtasks. On a task: done or open again"),
    ("Tab, Shift+Tab", "Indent or outdent"),
    ("Alt+Up, Alt+Down", "Move a line"),
    ("Ctrl+Shift+P", "Make a line private (kept out of vendor files)"),
    ("Ctrl+Up, Ctrl+Down", "Fold or unfold the lines under a line"),
    ("Esc", "Stop typing in a line"),
    ("Up, Down", "Move between lines"),
    ("Enter, F2", "After Esc: type in the line again"),
    ("Space", "After Esc, on a task: done or open again"),
)

APP_KEY_ROWS: Rows = (
    ("Ctrl+K", "Command palette: jump to a vendor, topic, person, or date"),
    ("Ctrl+J", "Show or hide the Radar"),
    ("Alt+Left, Alt+Right", "Previous or next day"),
    ("Alt+Home", "Today"),
    ("Ctrl+F", "Search"),
    ("Ctrl+Z", "Undo, when a message at the bottom offers it; while typing, it undoes the typing"),
    ("Esc", "Close a popup"),
)

RADAR_KEY_ROWS: Rows = (
    ("Up, Down", "Move between tasks"),
    ("Enter", "Jump to the task in its note"),
    ("Space", "Mark done, or open again"),
    ("U", "Add an update"),
    ("D", "Edit the due date"),
    ("W", "Edit waiting on"),
    ("Delete", "Drop the task"),
    ("O", "Open the record"),
    ("Period", "List every action"),
)

WITHOUT_CLAUDE = ("SAM Daybook works fully without Claude. To let Claude read your notes, set the folder Claude reads in "
                  "Settings, Paths, and add that folder in Claude. Claude reads copies there and cannot change your "
                  "notes.")

PRIVATE_SWITCH = "Private lines for Claude"

CLAUDE_LINES: Tuple[str, ...] = (
    "The folder Claude reads holds plain-text copies of your notes: open tasks, one file per day, one per vendor or "
    "topic, and saved recaps. SAM Daybook updates them about 10 seconds after each change.",
    "In Cowork or Claude Code, open the folder Claude reads. Claude Desktop needs a folder extension, if your admins "
    "allow one.",
    f"Private lines are in those copies too, marked (private), unless you turn off {PRIVATE_SWITCH} in Settings, "
    "Paths. They never reach vendor files.",
)


def _lists(rows: Rows) -> List[List[str]]:
    return [list(row) for row in rows]


def help_payload() -> Dict[str, Any]:
    """GET /api/help: each table as [keys, what they do] pairs, the Claude lines, and WITHOUT_CLAUDE."""
    return {"typing": _lists(TYPING_ROWS), "note_keys": _lists(NOTE_KEY_ROWS), "app_keys": _lists(APP_KEY_ROWS),
            "radar_keys": _lists(RADAR_KEY_ROWS), "claude": list(CLAUDE_LINES), "without_claude": WITHOUT_CLAUDE}
