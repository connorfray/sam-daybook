import pytest

from daybook.text import (fix_surrogates, fix_surrogates_deep, has_forbidden_dash, name_key, scrub_dashes, slug,
                          split_folder_name)

EM = chr(0x2014)
EN = chr(0x2013)


@pytest.mark.parametrize("raw,expected", [
    (f"Quote came in {EM} 3% uplift", "Quote came in, 3% uplift"),
    (f"word{EM}word", "word, word"),
    (f"- {EM} note", "- note"),
    (f"{EM} leading", "leading"),
    (f"ends with {EM}", "ends with"),
    (f"a, {EM} b", "a, b"),
    (f"a {EM}, b", "a, b"),
    (f"done {EM}.", "done."),
    (f"({EM} aside)", "(aside)"),
    (f"spaced {EN} en dash", "spaced, en dash"),
    (f"range 2023{EN}2026 stays", f"range 2023{EN}2026 stays"),
    ("no dashes here", "no dashes here"),
    (f"line one {EM}\nline two {EM} more", "line one\nline two, more"),
    ("", ""),
])
def test_scrub_dashes(raw, expected):
    out = scrub_dashes(raw)
    assert out == expected
    assert not has_forbidden_dash(out)


def test_has_forbidden_dash():
    assert has_forbidden_dash(f"a {EM} b")
    assert has_forbidden_dash(f"a{EM}b")
    assert has_forbidden_dash(f"a {EN} b")
    assert not has_forbidden_dash(f"2023{EN}2026")
    assert not has_forbidden_dash("plain - hyphen")


@pytest.mark.parametrize("name,expected", [
    ("Quillstream", "Quillstream"), ("Emberwick - Hosting", "Emberwick_Hosting"), ("B&K", "B_K"),
    ("T-Works", "T_Works"), ("4x4 Alternates", "4x4_Alternates"), ("Lumenfold", "Lumenfold"),
    ("", "Untitled"),
])
def test_slug(name, expected):
    assert slug(name) == expected


@pytest.mark.parametrize("folder,expected", [
    ("Lumenfold (Fennick Software Supply)", ("Lumenfold", "Fennick Software Supply")),
    ("Emberwick - Hosting", ("Emberwick - Hosting", None)),
    ("Emberwick - Hosting (Connection)", ("Emberwick - Hosting", "Connection")),
    ("Mossgate (Talmere)", ("Mossgate", "Talmere")),
    ("Quillstream", ("Quillstream", None)),
    ("(odd)", ("(odd)", None)),
])
def test_split_folder_name(folder, expected):
    assert split_folder_name(folder) == expected


def test_name_key():
    assert name_key("  DriftLine ") == name_key("driftline")
    assert name_key("Cloud  suite rollout") == "cloud suite rollout"


def test_fix_surrogates_deep_copies_and_repairs_every_string():
    """E2: lone surrogates become U+FFFD everywhere (keys too), a split pair becomes its emoji,
    the input is left alone, and any nesting depth works (no recursion)."""
    hi, lo, bad, emoji = chr(0xD83D), chr(0xDE00), chr(0xFFFD), chr(0x1F600)
    data = {"k" + hi: [hi, {"x" + lo: "a" + hi + lo + "b"}, (lo, 1)], "n": 5, "t": True, "z": None, "f": 1.5}
    fixed = fix_surrogates_deep(data)
    assert fixed == {"k" + bad: [bad, {"x" + bad: "a" + emoji + "b"}, [bad, 1]], "n": 5, "t": True, "z": None,
                     "f": 1.5}
    assert data["k" + hi][0] == hi and isinstance(data["k" + hi][2], tuple)          # the input is untouched
    assert fix_surrogates("plain " + emoji) == "plain " + emoji and fix_surrogates("") == ""
    assert fix_surrogates(lo + hi) == bad + bad and fix_surrogates(hi + hi + lo) == bad + emoji
    deep = cur = []
    for _ in range(5000):
        nxt = []
        cur.append(nxt)
        cur = nxt
    cur.append(hi)
    out = fix_surrogates_deep(deep)
    for _ in range(5000):
        out = out[0]
    assert out == [bad]
