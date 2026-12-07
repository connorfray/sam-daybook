"""Copy lint: no developer jargon in the text a user reads.

The interface text is every .js file under web\\js and web\\index.html, read whole (strings, labels and comments
alike), and the string constants of daybook\\*.py that are not docstrings (messages, labels, log lines and file
templates), read with ast: docstrings are for developers. Case is ignored, so a word that starts a sentence counts.
"""
from __future__ import annotations

import ast
from pathlib import Path
from typing import Iterator, List, Optional, Set, Tuple

ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_UI_WORDS = ("desktop shortcut", "Vendors root", "People seed", "seed file", "core md")

# (file, constant) pairs the lint leaves out: a constant that is a file name, never shown as text. The app has none;
# copy_hits takes the set so a test can show how one counts.
EXEMPT: Set[Tuple[str, str]] = set()


def docstrings(tree: ast.AST) -> Set[int]:
    """The ids of the string nodes that are docstrings: the first statement of a module, class or function."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                found.add(id(first.value))
    return found


def python_strings(path: Path) -> Iterator[str]:
    """Every str constant in a Python file that is not a docstring (f-string parts too)."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    skip = docstrings(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            yield node.value


def ui_texts(root: Path, exempt: Optional[Set[Tuple[str, str]]] = None) -> Iterator[Tuple[str, str]]:
    """(path relative to root, text) for each piece of interface text under root."""
    exempt = EXEMPT if exempt is None else exempt
    js = root / "web" / "js"
    pages = sorted(js.rglob("*.js")) if js.is_dir() else []
    index = root / "web" / "index.html"
    for path in pages + ([index] if index.is_file() else []):
        yield path.relative_to(root).as_posix(), path.read_text(encoding="utf-8")
    code = root / "daybook"
    for path in sorted(code.glob("*.py")) if code.is_dir() else []:
        rel = path.relative_to(root).as_posix()
        for text in python_strings(path):
            if (rel, text) not in exempt:
                yield rel, text


def copy_hits(root: Path, exempt: Optional[Set[Tuple[str, str]]] = None) -> List[Tuple[str, str]]:
    """(file, word) once for each forbidden word in a file's interface text, sorted."""
    hits = set()
    for rel, text in ui_texts(root, exempt):
        low = text.lower()
        hits.update((rel, word) for word in FORBIDDEN_UI_WORDS if word.lower() in low)
    return sorted(hits)


def plant_js(root: Path, text: str) -> Path:
    path = root / "web" / "js" / "x.js"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_the_lint_covers_the_interface_text():
    files = {rel for rel, _ in ui_texts(ROOT)}
    assert {"web/index.html", "web/js/main.js", "web/js/views/settings.js", "daybook/app.py", "daybook/mirror.py"} <= files


def test_no_jargon_words_in_ui_strings():
    assert copy_hits(ROOT) == []


def test_the_lint_catches_a_planted_word(tmp_path):
    plant_js(tmp_path, 'toast("Start it from the desktop shortcut")')
    assert copy_hits(tmp_path) == [("web/js/x.js", "desktop shortcut")]


def test_python_constants_count_and_docstrings_do_not(tmp_path):
    code = tmp_path / "daybook"
    code.mkdir()
    (code / "a.py").write_text('"""Reads the Vendors root."""\n\ndef f():\n    """Reads the people seed."""\n    return 1\n',
                               encoding="utf-8")
    (code / "b.py").write_text('MESSAGE = f"Pick the {x} under the Vendors Root"\n', encoding="utf-8")
    exempt = {("daybook/config.py", "People seed TEST.md")}
    (code / "config.py").write_text('A = "People seed TEST.md"\nB = "People seed notes"\n', encoding="utf-8")
    assert copy_hits(tmp_path, exempt) == [("daybook/b.py", "Vendors root"), ("daybook/config.py", "People seed")]
    (code / "config.py").write_text('A = "People seed TEST.md"\n', encoding="utf-8")
    (code / "c.py").write_text('A = "People seed TEST.md"\n', encoding="utf-8")
    assert copy_hits(tmp_path, exempt) == [("daybook/b.py", "Vendors root"), ("daybook/c.py", "People seed")]
