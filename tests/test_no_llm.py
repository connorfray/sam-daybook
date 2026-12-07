"""Level 0 guard (LLM-F8): SAM Daybook works with no LLM and talks to nothing but itself.

The guards pin what is true today, and the planted tests show that each one can fail:

- Network modules (socket, ssl, http.client, urllib.request and the like) are used only by the launcher
  (daybook\\__main__.py) and the server (daybook\\app.py), and every host or URL literal in network code names this
  PC: 127.0.0.1, or localhost, the other name the server answers to. A module that uses no network module may name
  any site (a link in a setting, say): it cannot reach it.
- No runtime requirement is an LLM package.
- The page asks only its own server: no fetch call in web\\js names http:// or https://.

Everything here reads files as text (ast for Python, re for JavaScript); nothing opens a connection.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Dict, Iterator, List, Set, Tuple

ROOT = Path(__file__).resolve().parent.parent

# Modules that open connections: the standard library's clients, the browser, and the usual third-party HTTP clients
# (none of the third-party ones is in requirements.lock)
NETWORK_MODULES = ("socket", "ssl", "http.client", "urllib.request", "ftplib", "imaplib", "poplib", "smtplib",
                   "xmlrpc.client", "webbrowser", "aiohttp", "httpx", "requests", "urllib3", "websockets")
NETWORK_FILES = ("daybook/__main__.py", "daybook/app.py")     # the launcher and the server
LOOPBACK = ("127.0.0.1", "localhost")                         # the hosts the server answers to (SecurityMiddleware)
# scheme://host...; a host that a template fills in ({} or %s) is not a literal
URL_RE = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s'\"<>`]*")
# a host on its own, with or without a port: an IPv4 or IPv6 address, localhost, or a name on a common public suffix
# (module, logger and file names such as daybook.app or app.log are not hosts)
HOST_RE = re.compile(r"(?i)(\d{1,3}(?:\.\d{1,3}){3}|localhost|\[[0-9a-f.]*:[0-9a-f:.]*\]|[0-9a-f]*::[0-9a-f]*|"
                     r"(?:[a-z0-9-]+\.)+(?:com|net|org|edu|gov|io|ai))(?::\S*)?")
LLM_PACKAGES = re.compile(r"(?i)\b(anthropic|openai|mcp|langchain|llama|google-generativeai)\b")
# the calls through which a page script asks for something over the network, read to their closing parenthesis,
# and the module named by each import ... from "..." or import "..."
REQUEST_CALL_RE = re.compile(r"\b(?:fetch|sendBeacon|WebSocket|EventSource|import)\s*\(")
MODULE_RE = re.compile(r"\b(?:from|import)\s*([\"'`])(.*?)\1")
ABSOLUTE_RE = re.compile(r"(?i)https?://|[\"'`]//")           # http://, https:// or a protocol-relative //host


def plant_py(root: Path, rel: str, text: str) -> Path:
    """Write one source file at root / rel (Python or JavaScript)."""
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Python: network code
# ---------------------------------------------------------------------------

def dotted(node: ast.AST) -> str:
    """The dotted name of an expression, like urllib.request.urlopen; "" when it does not start with a plain name."""
    parts: List[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    return ".".join([node.id] + parts[::-1]) if isinstance(node, ast.Name) else ""


def network_modules(tree: ast.AST) -> Set[str]:
    """The network modules a module uses: by import, from ... import, importlib.import_module("...") or
    __import__("..."), or by a dotted name such as urllib.request.urlopen."""
    names: List[str] = []
    dotted_names: List[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names += [node.module] + [f"{node.module}.{alias.name}" for alias in node.names]
        elif (isinstance(node, ast.Call) and dotted(node.func).rsplit(".", 1)[-1] in ("import_module", "__import__")
              and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
            names.append(node.args[0].value)
        elif isinstance(node, ast.Attribute):
            dotted_names.append(dotted(node))
    found = {m for m in NETWORK_MODULES for name in names if name == m or name.startswith(m + ".")}
    # urllib.request.urlopen also works after import urllib.parse, once another module imported urllib.request. A
    # plain name (socket, requests) is left to the imports, since a variable may carry that name.
    found |= {m for m in NETWORK_MODULES if "." in m
              for name in dotted_names if name == m or name.startswith(m + ".")}
    return found


def docstring_ids(tree: ast.AST) -> Set[int]:
    """The ids of the string nodes that are docstrings: the first statement of a module, class or function."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)):
                found.add(id(first.value))
    return found


def module_constants(tree: ast.Module) -> Dict[str, str]:
    """NAME = "text" at the top of a module, so that f"http://{HOST}:{port}/" reads as http://127.0.0.1:{}/."""
    found: Dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            found.update((t.id, node.value.value) for t in targets if isinstance(t, ast.Name))
    return found


def literals(tree: ast.Module) -> Iterator[str]:
    """Every string literal in a module but its docstrings. An f-string is one text, with a module constant in place
    of its name and {} for any other value."""
    names = module_constants(tree)
    skip = docstring_ids(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            skip.update(id(part) for part in ast.walk(node) if part is not node)
    for node in ast.walk(tree):
        if id(node) in skip:
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.value
        elif isinstance(node, ast.JoinedStr):
            yield "".join(part.value if isinstance(part, ast.Constant)
                          else names.get(getattr(part.value, "id", None), "{}") for part in node.values)


def url_host(url: str) -> str:
    """The host of scheme://[user@]host[:port]/..., lowercased; "" when it is empty or a template fills it in."""
    authority = re.split(r"[/?#]", url.split("://", 1)[1], maxsplit=1)[0].rsplit("@", 1)[-1]
    host = authority[1:].split("]", 1)[0] if authority.startswith("[") else authority.split(":", 1)[0]
    return "" if re.search(r"[{}%$]", host) else host.lower()


def far_targets(tree: ast.Module) -> List[str]:
    """The URLs and hosts in a module's string literals that name another computer."""
    far = []
    for text in literals(tree):
        far += [url for url in URL_RE.findall(text) if url_host(url) not in ("",) + LOOPBACK]
        whole = HOST_RE.fullmatch(text.strip())
        if whole and whole.group(1).lower() not in LOOPBACK:
            far.append(text.strip())
    return far


def network_hits(root: Path) -> List[Tuple[str, str]]:
    """(file, what) for each way the Python code under root\\daybook could reach another computer, sorted.

    Only network code counts: a module that uses a network module. It is a hit by each URL or host it names other
    than 127.0.0.1 and localhost. A module outside NETWORK_FILES that names none is a hit by the network modules it
    uses, since only the launcher and the server may use them at all.
    """
    hits = set()
    for path in sorted((root / "daybook").rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        modules = network_modules(tree)
        if not modules:
            continue
        far = far_targets(tree)
        if not far and rel not in NETWORK_FILES:
            far = sorted(modules)
        hits.update((rel, what) for what in far)
    return sorted(hits)


def test_network_code_is_loopback_only():
    assert network_hits(ROOT) == []
    # the guard reads the launcher: its bind test and its ping, whose URL (an f-string) resolves HOST to 127.0.0.1
    main = ast.parse((ROOT / "daybook" / "__main__.py").read_text(encoding="utf-8"))
    assert {"socket", "urllib.request"} <= network_modules(main)
    assert any(text.startswith("http://127.0.0.1:") for text in literals(main))


def test_the_network_guard_catches_a_planted_call(tmp_path):
    plant_py(tmp_path, "daybook/x.py", 'import urllib.request\nurllib.request.urlopen("https://example.com")\n')
    assert network_hits(tmp_path) == [("daybook/x.py", "https://example.com")]


def test_the_network_guard_reads_hosts_and_imports(tmp_path):
    """A bare host in the launcher, a host behind an f-string in the server, a network import with only loopback
    elsewhere, and a link in a module with no network code (not a hit)."""
    plant_py(tmp_path, "daybook/__main__.py", 'import socket\nHOST = "0.0.0.0"\n')
    plant_py(tmp_path, "daybook/app.py", 'import urllib.request\nSITE = "example.com"\n'
                                         'HOSTS = ("127.0.0.1", "localhost")\n'
                                         'urllib.request.urlopen(f"https://{SITE}/v1")\n')
    plant_py(tmp_path, "daybook/feed.py", 'from socket import create_connection\nTARGET = ("127.0.0.1", 9)\n')
    plant_py(tmp_path, "daybook/config.py", 'HELP = "https://example.com/help"\n')
    assert network_hits(tmp_path) == [("daybook/__main__.py", "0.0.0.0"), ("daybook/app.py", "example.com"),
                                      ("daybook/app.py", "https://example.com/v1"), ("daybook/feed.py", "socket")]


# ---------------------------------------------------------------------------
# Packages
# ---------------------------------------------------------------------------

def test_no_llm_package_is_required():
    for f in ("requirements.txt", "requirements.lock"):
        text = (ROOT / f).read_text(encoding="utf-8")
        assert "fastapi" in text, f                     # the file the app runs on, not an empty one
        assert not LLM_PACKAGES.search(text), (f, LLM_PACKAGES.search(text))


# ---------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------

def request_calls(root: Path) -> List[Tuple[str, str]]:
    """(file, text) for each request the page scripts under root\\web\\js can make: each fetch, sendBeacon,
    WebSocket, EventSource or import() call up to its closing parenthesis, and each module an import names."""
    found = []
    for path in sorted((root / "web" / "js").rglob("*.js")):
        rel, text = path.relative_to(root).as_posix(), path.read_text(encoding="utf-8")
        for match in REQUEST_CALL_RE.finditer(text):
            depth, end = 1, match.end()
            while depth and end < len(text):
                depth += {"(": 1, ")": -1}.get(text[end], 0)
                end += 1
            found.append((rel, text[match.start():end]))
        found += [(rel, match.group(0)) for match in MODULE_RE.finditer(text)]
    return found


def absolute_requests(root: Path) -> List[Tuple[str, str]]:
    """The requests that name a host: http://, https:// or a protocol-relative //host, sorted."""
    return sorted((rel, call) for rel, call in request_calls(root) if ABSOLUTE_RE.search(call))


def test_the_frontend_fetches_only_relative_paths(tmp_path):
    assert absolute_requests(ROOT) == []
    # every fetch is in api.js and takes its URL from apiUrl, which builds /api/... paths
    fetches = [(rel, call) for rel, call in request_calls(ROOT) if call.startswith("fetch")]
    assert len(fetches) >= 2
    assert all(rel == "web/js/api.js" and call.startswith("fetch(apiUrl(") for rel, call in fetches), fetches
    # a planted script shows the check can fail
    plant_py(tmp_path, "web/js/x.js", 'import { a } from "https://cdn.example.com/a.js";\n'
                                      'fetch("/api/ping");\nfetch("https://example.com/api", { method: "GET" });\n')
    assert absolute_requests(tmp_path) == [("web/js/x.js", 'fetch("https://example.com/api", { method: "GET" })'),
                                           ("web/js/x.js", 'from "https://cdn.example.com/a.js"')]
