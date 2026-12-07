"""Looks: the setting `look` picks Classic or one of five other looks, each with a day and a
night version that the Theme setting chooses between.

The setting: its default, each value saved, anything else refused with a plain message, and the bootstrap and settings
answers that carry it to the window. A look is only how the window is drawn: saving one changes no file the app writes.

The style sheets: web/css/looks.css holds the five looks beside Classic. The checks read every color of every look
from the CSS itself and measure the pairs the app draws, in both themes, and they hold looks.css to the setting: the
same looks, each with both themes and every color token.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Tuple

from daybook import app as app_module
from daybook import config

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"

LOOKS = ("classic", "paper", "vivid", "editorial", "blueprint", "pixel")
LOOK_ERROR = "Look must be classic, paper, vivid, editorial, blueprint, or pixel"


def ok(response, status=200):
    assert response.status_code == status, (response.request.method, str(response.request.url),
                                            response.status_code, response.text)
    return response.json()


# ---------------------------------------------------------------------------
# The setting
# ---------------------------------------------------------------------------

def test_the_look_is_classic_until_one_is_picked(client, ctx, fresh_client):
    assert config.DEFAULT_SETTINGS["look"] == "classic"
    assert app_module.SETTING_CHOICES["look"] == LOOKS
    assert ctx.settings.get("look") == "classic" and not ctx.settings.is_stored("look")
    for c in (client, fresh_client):                       # a set-up profile and a new install
        assert ok(c.get("/api/bootstrap"))["settings"]["look"] == "classic"
        assert ok(c.get("/api/settings"))["settings"]["look"] == "classic"


def test_each_look_is_saved_and_reaches_the_window(client, ctx):
    for look in LOOKS[1:] + LOOKS[:1]:                      # the five new ones, then back to Classic
        answer = ok(client.patch("/api/settings", json={"look": look}))
        assert answer["settings"]["look"] == look and answer["restart_required"] == []
        assert ctx.settings.get("look") == look
        assert ok(client.get("/api/bootstrap"))["settings"]["look"] == look
        assert ok(client.get("/api/settings"))["settings"]["look"] == look
    assert ok(client.patch("/api/settings", json={"look": "vivid", "theme": "dark"}))["settings"]["theme"] == "dark"
    assert (ctx.settings.get("look"), ctx.settings.get("theme")) == ("vivid", "dark")      # the look leaves Theme alone


def test_a_look_the_app_does_not_know_is_refused(client, ctx):
    ok(client.patch("/api/settings", json={"look": "paper"}))
    for bad in ("neon", "Paper", "", None, 3, True, ["paper"], "paper "):
        response = client.patch("/api/settings", json={"look": bad})
        assert response.status_code == 400, (bad, response.status_code, response.text)
        assert response.json() == {"error": LOOK_ERROR}, (bad, response.text)
    # one bad value refuses the whole save
    assert client.patch("/api/settings", json={"theme": "dark", "look": "neon"}).status_code == 400
    assert (ctx.settings.get("look"), ctx.settings.get("theme")) == ("paper", "system")


def tree(folder: Path) -> Dict[str, Tuple[int, bytes]]:
    """Every file under folder: its change time and its bytes."""
    return {p.relative_to(folder).as_posix(): (p.stat().st_mtime_ns, p.read_bytes())
            for p in sorted(folder.rglob("*")) if p.is_file()}


def test_a_look_changes_no_file_the_app_writes(client, ctx):
    """The folder Claude reads, the vendor notes files and the sync log stay as they were, byte for byte and untouched:
    a look is stored as one settings row and starts no background work."""
    ok(client.post("/api/categories/rescan"))
    ctx.mirror.startup()
    ctx.sync.reconcile_all()
    folders = [Path(ctx.settings.get("mirror_root")), Path(ctx.settings.get("vendors_root")), Path(ctx.profile.logs_dir)]
    before = [tree(folder) for folder in folders]
    assert before[0] and before[1], "the test needs files in the folder Claude reads and the Vendors folder"
    for look in LOOKS[1:] + LOOKS[:1]:
        ok(client.patch("/api/settings", json={"look": look}))
    assert [tree(folder) for folder in folders] == before
    assert ctx.settings.is_stored("look")


def test_the_frontend_lists_the_same_looks(client):
    """state.js holds the list Settings shows and main.js checks a cached look against: the setting's values, in order,
    each with its label (the name with a capital)."""
    text = (WEB / "js" / "state.js").read_text(encoding="utf-8")
    found = re.search(r"export const LOOKS = \[(.*?)\];", text, re.DOTALL)
    assert found, "state.js has no LOOKS list"
    pairs = re.findall(r'\[\s*"([a-z]+)"\s*,\s*"([A-Za-z]+)"\s*\]', found.group(1))
    assert tuple(value for value, _label in pairs) == app_module.SETTING_CHOICES["look"]
    assert [label for _value, label in pairs] == [value.capitalize() for value, _label in pairs]


# ---------------------------------------------------------------------------
# The style sheets: every look's colors, read from the CSS itself
# ---------------------------------------------------------------------------
#
# A look is a set of values for the color tokens of app.css, once for the light theme and once for the dark one, and a
# few colors that app.css and day.css write as plain values (the Radar's card edge, guide and tray, a toast's marks,
# the dark selection color). The checks below read all of them from the style sheets, follow the cascade for each look
# and theme, and measure the pairs the app draws: text on every ground it sits on at 4.5:1 (WCAG 1.4.3), field edges,
# focus rings and status marks at 3:1 (1.4.11), filled buttons, toasts, and the 10 category chips over each ground.
# Classic is measured the same way, from app.css and day.css alone, so the checks hold for today's app too.

CSS = WEB / "css"
THEMES = ("light", "dark")
NEW_LOOKS = tuple(app_module.SETTING_CHOICES["look"][1:])
SHADOW = "shadow-pop"            # the one color token that is a shadow, not a color


def sheet_text() -> Dict[str, str]:
    return {name: (CSS / name).read_text(encoding="utf-8") for name in ("app.css", "day.css", "looks.css")}


def split_top(text: str, sep: str) -> List[str]:
    """text split on sep, but not inside brackets."""
    parts, depth, last = [], 0, 0
    for i, ch in enumerate(text):
        depth += (ch in "([") - (ch in ")]")
        if ch == sep and depth == 0:
            parts.append(text[last:i])
            last = i + 1
    return parts + [text[last:]]


def parse_rules(css: str, media: str = "") -> List[Tuple[str, str, Dict[str, str]]]:
    """(media query or "", selector, {property: value}) for every style rule, one entry per selector of a list."""
    text = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)
    out, pos = [], 0
    while True:
        start = text.find("{", pos)
        if start < 0:
            return out
        head = " ".join(text[pos:start].split())
        depth, end = 1, start + 1
        while depth:
            depth += (text[end] == "{") - (text[end] == "}")
            end += 1
        body = text[start + 1:end - 1]
        pos = end
        if head.startswith(("@media", "@container", "@supports")):
            out += parse_rules(body, head)
        elif not head.startswith("@"):                      # @keyframes hold no token
            declarations = {}
            for piece in split_top(body, ";"):
                name, colon, value = piece.partition(":")
                if colon and name.strip():
                    declarations[name.strip()] = " ".join(value.split())
            out += [(media, " ".join(selector.split()), declarations) for selector in split_top(head, ",")]


ROOT_PART = re.compile(r':root|\[data-theme="(dark|light)"\]|\[data-look(?:="([a-z]+)")?\]')


class Sheets:
    """The rules of app.css, day.css and looks.css in source order, and what they give a look in a theme."""

    def __init__(self, text: Dict[str, str]):
        self.rules = [rule for name in ("app.css", "day.css", "looks.css") for rule in parse_rules(text[name])]
        self.looks_rules = parse_rules(text["looks.css"])

    def cascade(self, look: str, theme: str, tail: str = "") -> Dict[str, str]:
        """The declarations for the page root (tail "") or for an element under it (tail ".radar", ".toast",
        "::selection", ".cat-3") as look and theme, later and more specific rules winning. Rules inside a media
        query are left out: the one there is the guard for a window with no data-theme yet."""
        found = []
        for order, (media, selector, declarations) in enumerate(self.rules):
            if media:
                continue
            if not tail:
                head = selector
            elif selector == tail:
                head = ""
            elif selector.endswith(" " + tail):
                head = selector[:-len(tail) - 1]
            else:
                continue
            weight, fits, rest = 0, bool(head or tail), head
            while rest and fits:
                part = ROOT_PART.match(rest)
                if not part:
                    fits = False                              # the rule is for another element
                    break
                weight += 1
                if part.group(1) and part.group(1) != theme:
                    fits = False
                if part.group(0).startswith("[data-look") and (look == "classic" or part.group(2) not in (None, look)):
                    fits = False
                rest = rest[part.end():]
            if fits:
                found.append((weight, order, declarations))
        merged: Dict[str, str] = {}
        for _weight, _order, declarations in sorted(found, key=lambda f: (f[0], f[1])):
            merged.update(declarations)
        return merged


def color_names(sheets: Sheets) -> List[str]:
    """The color tokens of app.css: every custom property of :root whose value is a color, and the popover shadow."""
    root = next(d for media, selector, d in sheets.rules if selector == ":root" and not media)
    return [name[2:] for name, value in root.items()
            if name.startswith("--") and (re.match(r"#|rgba?\(", value) or name == "--" + SHADOW)]


def resolve(value: str, scope: Dict[str, str], depth: int = 0) -> str:
    """value with each var(--name) replaced by its value in scope (a fallback after a comma is used when unset)."""
    assert depth < 8, f"var() loop in {value}"

    def swap(match):
        name, _comma, fallback = match.group(1).partition(",")
        found = scope.get(name.strip())
        return resolve(found if found is not None else fallback.strip(), scope, depth + 1)
    return re.sub(r"var\(([^()]*)\)", swap, value)


def rgba(color: str) -> Tuple[float, float, float, float]:
    color = color.strip()
    mix = re.fullmatch(r"color-mix\(in srgb, (.+?) ([\d.]+)%, transparent\)", color)
    if mix:
        r, g, b, a = rgba(mix.group(1))
        return (r, g, b, a * float(mix.group(2)) / 100)
    if re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
        return tuple(int(color[i:i + 2], 16) for i in (1, 3, 5)) + (1.0,)
    found = re.fullmatch(r"rgba?\(([^()]+)\)", color)
    assert found, f"not a color the checks read: {color!r}"
    parts = [float(p) for p in found.group(1).split(",")]
    return (parts[0], parts[1], parts[2], parts[3] if len(parts) > 3 else 1.0)


def over(top: str, under: Tuple[float, float, float]) -> Tuple[float, float, float]:
    """top (it may be translucent) drawn over the opaque color under."""
    r, g, b, a = rgba(top)
    return tuple(c * a + u * (1 - a) for c, u in zip((r, g, b), under))


def luminance(rgb: Tuple[float, float, float]) -> float:
    def channel(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = rgb
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def ratio(fg: str, *grounds: str) -> float:
    """WCAG contrast of fg on its grounds: the last ground is opaque, each one before it is drawn over the next, and
    fg over them all. ratio(text, tint, surface) is text on a tint over the surface."""
    back = rgba(grounds[-1])[:3]
    for ground in reversed(grounds[:-1]):
        back = over(ground, back)
    a, b = luminance(over(fg, back)), luminance(back)
    return (max(a, b) + 0.05) / (min(a, b) + 0.05)


def look_colors(sheets: Sheets, look: str, theme: str) -> Dict[str, object]:
    """Every color the checks need for one look and theme, as the cascade leaves it."""
    root = sheets.cascade(look, theme)
    t = {name[2:]: resolve(value, root) for name, value in root.items() if name.startswith("--")}
    radar = {**root, **sheets.cascade(look, theme, ".radar")}
    toast = {**root, **sheets.cascade(look, theme, ".toast")}
    icon = {**toast, **sheets.cascade(look, theme, ".toast-icon")}
    bad = {**toast, **sheets.cascade(look, theme, ".toast.error .toast-icon")}
    warn = {**toast, **sheets.cascade(look, theme, ".toast.warn .toast-icon")}
    action = {**toast, **sheets.cascade(look, theme, ".toast-action")}
    dismiss = {**toast, **sheets.cascade(look, theme, ".toast .icon-btn")}
    # the focus ring of a toast's buttons: the outline every focused part takes, and what a rule gives it on a toast
    ring = ""
    for declarations in (sheets.cascade(look, theme, ":focus-visible"), sheets.cascade(look, theme, ".toast :focus-visible")):
        for name, value in declarations.items():
            if name in ("outline", "outline-color"):
                ring = value.split()[-1] if name == "outline" else value
    cats = []
    for n in range(10):
        chip = {**root, **sheets.cascade(look, theme, f".cat-{n}")}
        cats.append((resolve(chip["--cat-bg"], chip), resolve(chip["--cat-fg"], chip)))
    return {
        "t": t, "cats": cats,
        "edge": resolve(radar["--edge"], radar), "guide": resolve(radar["--guide"], radar),
        "tray": resolve(radar["--tray"], radar), "tray-muted": resolve(radar["--tray-muted"], radar),
        "toast-mark": resolve(icon["color"], icon), "toast-action": resolve(action["color"], action),
        "toast-bad": resolve(bad["color"], bad), "toast-warn": resolve(warn["color"], warn),
        "toast-dismiss": resolve(dismiss["color"], dismiss), "toast-ring": resolve(ring, toast),
        "selection": resolve(sheets.cascade(look, theme, "::selection")["background"], root),
        # a wash or grid a look draws over a ground (rgba stops of its --wash and --grid values)
        "veils": [(name[2:], stop) for name in ("--wash", "--grid") if name in root
                  for stop in sorted(set(re.findall(r"rgba\([^()]+\)", resolve(root[name], root))))],
    }


def contrast_rows(c: Dict[str, object]) -> List[Tuple[str, float, float]]:
    """(what, its ratio, the least it may be) for one look and theme."""
    t, cats = c["t"], c["cats"]
    rows = []
    for g in ("bg", "surface", "surface-2"):
        for role in ("text", "muted-strong", "accent-text", "overdue-text", "soon-text", "waiting-text"):
            rows.append((f"{role} on {g}", ratio(t[role], t[g]), 4.5))
    for g in ("bg", "surface"):
        rows.append((f"muted on {g}", ratio(t["muted"], t[g]), 4.5))
        rows.append((f"control-edge (a field's edge) on {g}", ratio(t["control-edge"], t[g]), 3.0))
        rows.append((f"accent (focus ring, selected tab) on {g}", ratio(t["accent"], t[g]), 3.0))
        for mark in ("overdue", "due-soon", "waiting", "ok", "pending"):
            rows.append((f"{mark} (mark) on {g}", ratio(t[mark], t[g]), 3.0))
    rows.append(("on-accent on accent-strong (filled button)", ratio(t["on-accent"], t["accent-strong"]), 4.5))
    rows.append(("on-accent on accent-strong-hover", ratio(t["on-accent"], t["accent-strong-hover"]), 4.5))
    rows.append(("toast-fg on toast-bg", ratio(t["toast-fg"], t["toast-bg"]), 4.5))
    grounds = [("bg", t["bg"]), ("surface", t["surface"]), ("the Radar's tray", c["tray"])]
    for g, ground in grounds:
        rows.append((f"accent-text on accent-soft over {g}", ratio(t["accent-text"], t["accent-soft"], ground), 4.5))
        rows.append((f"text on accent-soft over {g}", ratio(t["text"], t["accent-soft"], ground), 4.5))
        for status in ("overdue", "soon", "waiting"):
            rows.append((f"{status}-text on {status}-soft over {g}",
                         ratio(t[f"{status}-text"], t[f"{status}-soft"], ground), 4.5))
        rows.append((f"text on highlight over {g}", ratio(t["text"], t["highlight"], ground), 4.5))
        for n, (tint, ink) in enumerate(cats):
            rows.append((f"category chip {n} on its tint over {g}", ratio(ink, tint, ground), 4.5))
    # rows that take the hover or active wash, and the current page in the sidebar
    for g in ("bg", "surface"):
        for wash in ("hover", "active"):
            rows.append((f"text on {wash} over {g}", ratio(t["text"], t[wash], t[g]), 4.5))
            rows.append((f"muted-strong on {wash} over {g}", ratio(t["muted-strong"], t[wash], t[g]), 4.5))
        rows.append((f"accent-text on hover over {g}", ratio(t["accent-text"], t["hover"], t[g]), 4.5))
        rows.append((f"accent-text (icon) on active over {g}", ratio(t["accent-text"], t["active"], t[g]), 3.0))
    # the Radar: its subtask tray, the guide on it, and the edge of its cards on the panel
    rows.append(("text on the Radar's tray", ratio(t["text"], c["tray"]), 4.5))
    rows.append(("muted-strong on the Radar's tray", ratio(t["muted-strong"], c["tray"]), 4.5))
    rows.append(("the tray's muted text on the Radar's tray", ratio(c["tray-muted"], c["tray"]), 4.5))
    rows.append(("the Radar's guide on its tray", ratio(c["guide"], c["tray"]), 3.0))
    rows.append(("the Radar's card edge on bg (1.2 times the border's contrast there)", ratio(c["edge"], t["bg"]),
                 round(1.2 * ratio(t["border"], t["bg"]), 2)))
    # a toast: its icon and its button (text), the error and warning icons, and Dismiss
    rows.append(("toast button on toast-bg", ratio(c["toast-action"], t["toast-bg"]), 4.5))
    rows.append(("toast icon on toast-bg", ratio(c["toast-mark"], t["toast-bg"]), 3.0))
    rows.append(("toast error icon on toast-bg", ratio(c["toast-bad"], t["toast-bg"]), 3.0))
    rows.append(("toast warning icon on toast-bg", ratio(c["toast-warn"], t["toast-bg"]), 3.0))
    rows.append(("toast Dismiss on toast-bg", ratio(c["toast-dismiss"], t["toast-bg"]), 3.0))
    # the focus ring around a toast's buttons (Undo, Open, Dismiss) is drawn on the toast, not on the page
    rows.append(("focus ring of a toast's buttons on toast-bg", ratio(c["toast-ring"], t["toast-bg"]), 3.0))
    for g in ("bg", "surface"):
        rows.append((f"text on the selection color over {g}", ratio(t["text"], c["selection"], t[g]), 4.5))
    # a wash or grid behind the page: text over its strongest tint
    for name, veil in c["veils"]:
        for g in ("bg", "surface"):
            for role in ("text", "muted", "muted-strong", "accent-text", "overdue-text"):
                rows.append((f"{role} on the {name} {veil} over {g}", ratio(t[role], veil, t[g]), 4.5))
    return rows


def structure_problems(sheets: Sheets, choices: Tuple[str, ...]) -> List[str]:
    """What is wrong with the shape of looks.css: a look missing, one the setting does not know, a look without one
    of its themes, a color token a look does not set, or a Radar or toast color left to Classic's."""
    problems = []
    names = color_names(sheets)
    if len(names) != 35:
        problems.append(f"app.css has {len(names)} color tokens, not 35: every look sets each of them in both themes")
    named = set()
    for _media, selector, _d in sheets.looks_rules:
        named.update(re.findall(r'\[data-look="([^"]*)"\]', selector))
    for look in sorted(named - set(choices[1:])):
        problems.append(f'looks.css names a look the setting does not have: "{look}"')
    for look in choices[1:]:
        if look not in named:
            problems.append(f"looks.css has no look {look}")
            continue
        blocks = {"light": f'[data-look="{look}"]', "dark": f'[data-look="{look}"][data-theme="dark"]'}
        for theme, selector in blocks.items():
            own: Dict[str, str] = {}
            for media, sel, declarations in sheets.looks_rules:
                if sel == selector and not media:
                    own.update(declarations)
            if not own:
                problems.append(f"{look} has no {theme} tokens ({selector})")
                continue
            missing = [name for name in names if "--" + name not in own]
            if missing:
                problems.append(f"{look} {theme} does not set {', '.join('--' + m for m in missing)}")
            radar = {}
            toast = {}
            for media, sel, declarations in sheets.looks_rules:
                if not media and sel == f"{selector} .radar":
                    radar.update(declarations)
                if not media and sel == f"{selector} .toast":
                    toast.update(declarations)
            need = ("--edge", "--guide") + (("--tray",) if theme == "dark" else ())
            lacking = [name for name in need if name not in radar]
            if lacking:
                problems.append(f"{look} {theme} leaves the Radar's {', '.join(lacking)} to Classic")
            if theme == "light" and [n for n in ("--toast-mark", "--toast-bad", "--toast-warn") if n not in toast]:
                problems.append(f"{look} does not set its toast marks (--toast-mark, --toast-bad, --toast-warn)")
    return problems


def contrast_problems(sheets: Sheets, looks: Tuple[str, ...]) -> List[str]:
    problems = []
    for look in looks:
        for theme in THEMES:
            try:
                rows = contrast_rows(look_colors(sheets, look, theme))
            except (KeyError, AssertionError, StopIteration) as exc:
                problems.append(f"{look} {theme}: cannot be measured ({exc!r})")
                continue
            problems += [f"{look} {theme}: {what} is {got:.2f}:1, under {need}:1" for what, got, need in rows if got < need]
    return problems


def test_classic_passes_every_check():
    """Today's app, from app.css and day.css: the checks describe pairs it already keeps."""
    sheets = Sheets(sheet_text())
    assert contrast_problems(sheets, ("classic",)) == []
    rows = contrast_rows(look_colors(sheets, "classic", "light"))
    assert len(rows) == 110 and len(color_names(sheets)) == 35
    tight = min(rows, key=lambda row: row[1] / row[2])
    assert tight[0] == "soon-text on soon-soft over bg" and round(tight[1], 2) == 4.51, tight


def test_looks_css_holds_the_setting_s_looks_and_all_their_tokens():
    sheets = Sheets(sheet_text())
    assert structure_problems(sheets, app_module.SETTING_CHOICES["look"]) == []


def test_every_look_keeps_its_contrast_in_both_themes():
    sheets = Sheets(sheet_text())
    problems = contrast_problems(sheets, NEW_LOOKS)
    assert problems == [], "\n".join(problems)


def test_a_look_never_reuses_classic_s_slate_by_accident():
    """Each look's tokens are its own in both themes: a value shared with Classic is a status color, whose meaning
    stays with the look, never a ground, an ink or an accent."""
    sheets = Sheets(sheet_text())
    grounds = ("bg", "surface-2", "border", "text", "muted", "faint", "accent", "accent-text", "accent-strong",
               "muted-strong", "hover", "active", "toast-bg")
    for theme in THEMES:
        classic = look_colors(sheets, "classic", theme)
        for look in NEW_LOOKS:
            mine = look_colors(sheets, look, theme)
            same = [name for name in grounds if mine["t"][name] == classic["t"][name]]
            assert not same, (look, theme, same)
            assert (mine["edge"], mine["guide"]) != (classic["edge"], classic["guide"]), (look, theme)
            assert theme == "light" or mine["tray"] != classic["tray"], (look, theme)


def mutated(text: Dict[str, str], old: str, new: str, count: int = 1) -> Sheets:
    assert text["looks.css"].count(old) >= count, old
    return Sheets({**text, "looks.css": text["looks.css"].replace(old, new, count)})


def test_the_checks_catch_a_bad_value():
    """The same checks on looks.css with one thing wrong each time: each mistake is found and named."""
    text = sheet_text()
    choices = app_module.SETTING_CHOICES["look"]
    paper = text["looks.css"].index('[data-look="paper"] {')
    block = text["looks.css"][paper:text["looks.css"].index("}", paper)]
    muted = re.search(r"--muted: (#[0-9A-F]{6});", block).group(0)
    # 1: a muted text color too light for its grounds
    found = contrast_problems(mutated(text, muted, "--muted: #9A9A96;"), NEW_LOOKS)
    assert any(p.startswith("paper light: muted on bg is ") and p.endswith("under 4.5:1") for p in found), found
    assert all(p.startswith("paper light: ") for p in found), found
    # 2: a field edge that melts into the page
    edge = re.search(r"--control-edge: (#[0-9A-F]{6});", block).group(0)
    found = contrast_problems(mutated(text, edge, "--control-edge: #D8D7D0;"), NEW_LOOKS)
    assert any("paper light: control-edge (a field's edge) on surface is " in p for p in found), found
    # 3: a token left out, a theme left out, a look left out, a look the setting does not have
    found = structure_problems(mutated(text, muted, ""), choices)
    assert found == ["paper light does not set --muted"], found
    night = '[data-look="pixel"][data-theme="dark"]'
    found = structure_problems(mutated(text, night, night.replace("dark", "dim"), text["looks.css"].count(night)), choices)
    assert f"pixel has no dark tokens ({night})" in found, found
    vivid = '[data-look="vivid"]'
    found = structure_problems(mutated(text, vivid, vivid.replace("vivid", "vivd"), text["looks.css"].count(vivid)), choices)
    assert 'looks.css names a look the setting does not have: "vivd"' in found and "looks.css has no look vivid" in found, found
    assert structure_problems(Sheets(text), choices + ("neon",)) == ["looks.css has no look neon"]
    # 4: a toast button the look's own toast cannot show, and a Radar guide lost on its tray
    found = contrast_problems(mutated(text, "--toast-mark:", "--toast-mark: #1A1A19; --was:"), NEW_LOOKS)
    assert any("toast button on toast-bg is " in p for p in found), found
    radar = re.search(r'\[data-look="editorial"\]\[data-theme="dark"\] \.radar \{[^}]*--guide: (#[0-9A-F]{6})', text["looks.css"])
    found = contrast_problems(mutated(text, radar.group(0), radar.group(0).replace(radar.group(1), "#2D2824")), NEW_LOOKS)
    assert found and all(p.startswith("editorial dark: the Radar's guide on its tray is ") for p in found), found


def test_looks_css_is_linked_last_and_brings_no_file():
    """index.html links looks.css after pages.css, so a look's rules come last; the sheet itself loads nothing: no
    web font, no image, no other file (CONTRACTS: no build step, no CDN, no web fonts)."""
    index = (WEB / "index.html").read_text(encoding="utf-8")
    links = re.findall(r'<link rel="stylesheet" href="/static/css/([a-z]+\.css)">', index)
    assert links == ["app.css", "editor.css", "day.css", "pages.css", "looks.css"], links
    looks = (CSS / "looks.css").read_text(encoding="utf-8").lower()
    for banned in ("url(", "@import", "@font-face", "http:", "https:", "data:"):
        assert banned not in looks, banned


# ---------------------------------------------------------------------------
# Shape and type
# ---------------------------------------------------------------------------

TYPE_PROPERTIES = {"font", "font-family", "font-size", "font-weight", "font-style", "font-variant-numeric", "line-height",
                   "letter-spacing", "text-transform", "word-spacing"}
# the parts that hold note text: a day's lines, a record's and a task's lines, the Radar's task text, a recap, a hit
NOTE_PARTS = (".editor", ".ed-row", ".ed-main", ".ed-text", ".ed-input", ".pg-line", ".pg-line-text", ".pg-task-text",
              ".entry-body", ".radar-text", ".recap-lines", ".srch-snippet")
NOTE_TOKENS = ("--font", "--mono", "--fs", "--fs-meta", "--lh")
# the hooks every look shares: each lands a token on the parts it names, and falls back to what Classic has there
HOOK_FALLBACKS = {"font-family": ("var(--font-head, var(--font))", "var(--font-label, var(--font))"),
                  "font-variant-numeric": ("var(--head-figures, normal)",),
                  "font-size": ("var(--fs-label, var(--fs-meta))",),
                  "letter-spacing": ("var(--label-track, normal)",),
                  "text-transform": ("var(--label-case, none)",),
                  "box-shadow": ("var(--card-shadow, none)",)}


def looks_rules() -> List[Tuple[str, str, Dict[str, str]]]:
    return parse_rules((CSS / "looks.css").read_text(encoding="utf-8"))


def names_part(selector: str, part: str) -> bool:
    return re.search(re.escape(part) + r"(?![\w-])", selector) is not None


LOOK_TEST = re.compile(r'\[data-look(="[a-z]+")?\]')


def reaches_classic(selector: str) -> bool:
    """True for a selector that can match in Classic, the page with no data-look attribute. One that cannot starts
    with a test of that attribute: [data-look] or [data-look="name"], or a leading :is() or :where() whose every
    choice starts with one."""
    for wrap in (":is(", ":where("):
        if selector.startswith(wrap):
            depth, end = 0, len(wrap) - 1
            while end < len(selector):                      # the bracket that closes the list of choices
                depth += (selector[end] in "([") - (selector[end] in ")]")
                if depth == 0:
                    break
                end += 1
            return not all(LOOK_TEST.match(choice.strip()) for choice in split_top(selector[len(wrap):end], ","))
    return not LOOK_TEST.match(selector)


def test_every_rule_of_looks_css_is_for_a_look():
    """Classic is the page with no data-look attribute, and "Classic stays as it was" rests on looks.css never
    reaching it: every selector of the sheet, each part of a comma list and inside @media too, starts with a test of
    data-look. The sheet has no at-rule but @media either: keyframes, a font face or a layer would apply to Classic."""
    rules = looks_rules()
    assert len(rules) >= 60, len(rules)
    stray = sorted({f"{media} {selector}".strip() for media, selector, _d in rules if reaches_classic(selector)})
    assert not stray, f"{len(stray)} selectors of looks.css reach Classic: {stray}"
    text = re.sub(r"/\*.*?\*/", "", (CSS / "looks.css").read_text(encoding="utf-8"), flags=re.DOTALL)
    assert set(re.findall(r"@[\w-]+", text)) <= {"@media"}, sorted(set(re.findall(r"@[\w-]+", text)))
    for good in ('[data-look] .toast', '[data-look="paper"][data-theme="dark"] .radar', ':is([data-look="blueprint"], '
                 '[data-look="pixel"]) .btn', ':where([data-look="blueprint"], [data-look="pixel"]) input:checked'):
        assert not reaches_classic(good), good
    for bad in (".toast", ":root", "html[data-look] .toast", ':not([data-look]) .toast', '[data-looks] .toast',
                ':is([data-look="pixel"], .toast) .btn', ':is(.nav, [data-look]) .btn', '[data-theme="dark"] .toast'):
        assert reaches_classic(bad), bad


TWO_SQUARE = ':is([data-look="blueprint"], [data-look="pixel"])'      # how looks.css starts a rule those two share


def test_only_headings_and_small_labels_change_type():
    """The note text keeps --font, 15 px and its line height in every look: no look sets the note's tokens. Type is
    set by the hook rules for headings and small labels and, for Blueprint and Pixel alone, by their own rules for
    monospace capitals. No
    rule that sets type names a part that holds note text, so Paper, Vivid and Editorial keep the hooks' type alone."""
    typed = [(selector, d) for _media, selector, d in looks_rules() if set(d) & TYPE_PROPERTIES]
    assert typed, "looks.css sets no type: the heading and label hooks are gone"
    for selector, d in typed:
        assert selector.startswith(("[data-look] :is(", TWO_SQUARE + " ")), f"{selector} sets {sorted(set(d) & TYPE_PROPERTIES)}"
        assert not [part for part in NOTE_PARTS if names_part(selector, part)], selector
    assert [selector for selector, _d in typed if selector.startswith(TWO_SQUARE)], "Blueprint and Pixel set no capitals"
    for _media, selector, d in looks_rules():
        assert not [token for token in NOTE_TOKENS if token in d], f"{selector} sets a token the note is drawn with"


def test_a_look_that_sets_no_shape_token_keeps_classic_s_shape():
    """Every hook reads a look's token with Classic's value as the fallback, so a look that leaves the token out is
    drawn as Classic there. Paper is that look: its 35 colors, its Radar and toast colors, and nothing else."""
    hooks = [(selector, d) for _media, selector, d in looks_rules() if selector.startswith("[data-look] :is(")
             and set(d) & set(HOOK_FALLBACKS)]
    assert len(hooks) >= 4, [selector for selector, _d in hooks]
    for selector, d in hooks:
        for name, value in d.items():
            assert name in HOOK_FALLBACKS and value in HOOK_FALLBACKS[name], f"{selector} {{ {name}: {value} }}"
    sheets = Sheets(sheet_text())
    colors = {"--" + name for name in color_names(sheets)}
    paper = [(selector, d) for _media, selector, d in looks_rules() if 'data-look="paper"' in selector]
    assert sorted(selector for selector, _d in paper) == sorted([
        '[data-look="paper"]', '[data-look="paper"][data-theme="dark"]', '[data-look="paper"] .radar',
        '[data-look="paper"][data-theme="dark"] .radar', '[data-look="paper"] .toast']), [s for s, _d in paper]
    for selector, d in paper:
        if selector.endswith("]"):
            assert set(d) == colors, (selector, sorted(set(d) ^ colors))
        else:
            assert all(name.startswith("--") for name in d), (selector, d)


def test_each_look_has_the_shape_and_type_of_its_preview():
    """The plan's table (BRIEF_75, Nov 18, 2026): Vivid 12 px corners (8 px for small parts), a card shadow and a wash;
    Editorial serif headings and 2 px corners; Blueprint and Pixel square corners and small labels in monospace
    capitals, Blueprint with its grid, Pixel with hard shadows and no transitions. 
    Blueprint's and Pixel's headings are monospace too, as its preview drew them."""
    sheets = Sheets(sheet_text())
    day = {look: sheets.cascade(look, "light") for look in NEW_LOOKS}
    night = {look: sheets.cascade(look, "dark") for look in NEW_LOOKS}
    classic = sheets.cascade("classic", "light")
    assert (classic["--radius"], classic["--radius-sm"]) == ("8px", "6px")
    assert (day["paper"]["--radius"], day["paper"]["--radius-sm"]) == ("8px", "6px")
    assert (day["vivid"]["--radius"], day["vivid"]["--radius-sm"]) == ("12px", "8px")
    assert (day["editorial"]["--radius"], day["editorial"]["--radius-sm"]) == ("2px", "2px")
    for look in ("blueprint", "pixel"):
        assert (day[look]["--radius"], day[look]["--radius-sm"]) == ("0px", "0px"), look
        assert day[look]["--font-label"] == "var(--mono)" and day[look]["--label-case"] == "uppercase", look
        assert float(day[look]["--label-track"].removesuffix("em")) > 0, look
        assert day[look]["--font-head"] == "var(--mono)", look            # monospace headings, as previewed
    assert day["editorial"]["--font-head"] == '"Iowan Old Style", "Charter", Georgia, Cambria, "Times New Roman", serif'
    assert float(day["editorial"]["--label-track"].removesuffix("em")) > 0
    for look in ("paper", "vivid"):
        assert "--font-head" not in day[look], look                       # these two keep the app's one type stack
    for theme in (day, night):
        assert theme["vivid"]["--wash"].count("radial-gradient(") == 2 and "--card-shadow" in theme["vivid"]
        assert theme["blueprint"]["--grid"].count("linear-gradient(") == 4
        assert re.fullmatch(r"0 0 0 1px var\(--control-edge\), 3px 3px 0 1px var\(--hard\)", theme["pixel"]["--card-shadow"])
        assert re.fullmatch(r"0 0 0 1px #[0-9A-F]{6}, 4px 4px 0 1px #[0-9A-F]{6}", theme["pixel"]["--shadow-pop"])
        for look in ("paper", "editorial", "blueprint"):
            assert "--card-shadow" not in theme[look], look
    assert day["pixel"]["--t"] == "0ms" and classic["--t"] == "140ms"
    # a wash or a grid is a few percent of its color, never more
    for look, name in (("vivid", "--wash"), ("blueprint", "--grid")):
        for theme in (day, night):
            alphas = [float(a) for a in re.findall(r"rgba\([^()]*, ([\d.]+)\)", theme[look][name])]
            assert alphas and max(alphas) <= 0.08, (look, alphas)


def test_the_cached_look_is_applied_by_a_plain_script_before_the_style_sheets():
    """index.html runs js/look.js first: a plain script (no module, so it runs before the first paint), ahead of the
    style sheets and of main.js. It reads the two cached names and nothing else: no import, no request."""
    index = (WEB / "index.html").read_text(encoding="utf-8")
    tag = '<script src="/static/js/look.js"></script>'
    assert index.count(tag) == 1
    assert index.index(tag) < index.index('<link rel="stylesheet"') < index.index('<script type="module" src="/static/js/main.js">')
    code = re.sub(r"//[^\n]*", "", (WEB / "js" / "look.js").read_text(encoding="utf-8"))
    for banned in ("import", "export", "fetch(", "XMLHttpRequest", "http:", "https:", "eval("):
        assert banned not in code, banned
    assert sorted(set(re.findall(r'"(daybook\.[a-z]+)"', code))) == ["daybook.look", "daybook.theme"]


# ---------------------------------------------------------------------------
# Blueprint and Pixel: monospace capitals, their own check boxes, a quiet disabled button
# ---------------------------------------------------------------------------
#
# The preview drew Blueprint's and Pixel's headings and buttons in the monospace font,
# in capitals. The rule for capitals: text in the app's own words, and dates, take them; a name someone typed keeps the
# case it was typed in (Lumenfold never reads LUMENFOLD). Only selectors tell the two apart, and these checks pin them. The
# pages themselves are checked in the browser: fe_harness.py selftest look_shapes and fe_test_a11y.py look_<name>.

CHECK_BOX = 'input[type="checkbox"]:not(.pg-switch)'
BUILT_SHEETS = ("app.css", "editor.css", "day.css", "pages.css")
# The headings set in capitals, as looks.css names them: a page's, a dialog's and a popover's title are left out
# where they hold a name (a record's and a person's page; Remap <name> and Overwrite <file>?; Link a row to <name>)
CAPITAL_HEADINGS = {
    ".nav-brand", ".day-title", ".page-header:not(.rec-header, .per-header) .page-title", ".set-title", ".set-subtitle",
    ".radar-title", ".firstrun-title", '.modal:not(.modal-confirm, :has([id="remap-path"])) > .modal-title',
    ":not(.rec-link) > .popover-head > .popover-title", ".help-title", ".hist-month", ".dp-title", ".ac-cal-title"}
# What joins the small labels there: a button with words (not Settings' jump bar), the card heads the app names (the
# Radar's groups by date, Coming up with its counts), and the fiscal quarter beside a day's title
SMALL_LABELS = {".btn:not(.set-jump > .btn)", ".radar-group:not(.is-category) .radar-group-title", ".coming-toggle",
                ".coming-count", ".coming-past", ".day-fy"}
# Parts whose text is a name someone typed (a vendor, a topic, a person, a task, a renewal row)
NAME_PARTS = (".rec-title", ".task-title", ".rec-feed-title", ".recap-group-name", ".radar-group-link",
              ".radar-person-name", ".nav-label", ".lib-name", ".ppl-name", ".chip", ".radar-text", ".coming-title")


def shared_rules(media: str = "") -> Dict[str, Dict[str, str]]:
    """The rules Blueprint and Pixel share, by what follows their common start, outside @media or in the one given."""
    out: Dict[str, Dict[str, str]] = {}
    for found, selector, declarations in looks_rules():
        if selector.startswith(TWO_SQUARE) and found == media:
            out.setdefault(selector[len(TWO_SQUARE):].strip(), {}).update(declarations)
    return out


def choices_of(selector: str) -> List[str]:
    """The choices of a selector written as one :is(a, b, c) list; a plain selector is its own one choice."""
    if not (selector.startswith(":is(") and selector.endswith(")")):
        return [selector]
    return [choice.strip() for choice in split_top(selector[4:-1], ",")]


def built_size(part: str) -> int:
    """The font size Classic's style sheets give a heading (.day-title: 24)."""
    for name in BUILT_SHEETS:
        found = re.search(r"(?m)^" + re.escape(part) + r" \{[^}]*?font-size: (\d+)px", (CSS / name).read_text(encoding="utf-8"))
        if found:
            return int(found.group(1))
    raise AssertionError(f"{part} has no font size in {BUILT_SHEETS}")


def test_blueprint_and_pixel_set_the_app_s_words_in_capitals_and_leave_names_alone():
    shared = shared_rules()
    cased = {selector: d for selector, d in shared.items() if "text-transform" in d}
    heads = [s for s, d in cased.items() if d["text-transform"] == "uppercase"]
    labels = [s for s, d in cased.items() if d["text-transform"] == "var(--label-case)"]
    own_case = [s for s, d in cased.items() if d["text-transform"] == "none"]
    assert (len(heads), len(labels)) == (1, 1) and len(cased) == 2 + len(own_case), sorted(cased)
    assert set(choices_of(heads[0])) == CAPITAL_HEADINGS, sorted(set(choices_of(heads[0])) ^ CAPITAL_HEADINGS)
    assert cased[heads[0]] == {"font-size": "var(--caps-size)", "line-height": "var(--caps-line)", "letter-spacing": "0.04em",
                               "text-transform": "uppercase"}, cased[heads[0]]
    assert set(choices_of(labels[0])) == SMALL_LABELS, sorted(set(choices_of(labels[0])) ^ SMALL_LABELS)
    assert cased[labels[0]] == {"font-family": "var(--font-label)", "font-size": "var(--fs-label)",
                                "letter-spacing": "var(--label-track)", "text-transform": "var(--label-case)"}, cased[labels[0]]
    # Clear <a person's name>, in the Waiting on picker, is a button whose words hold a name: its case comes back,
    # in a rule after the one for buttons
    assert own_case == [".people-pop .popover-foot .btn"] and cased[own_case[0]] == {"text-transform": "none"}, own_case
    assert list(shared).index(own_case[0]) > list(shared).index(labels[0])
    # no rule for capitals names a part that holds a name
    for selector in heads + labels:
        assert not [part for part in NAME_PARTS if names_part(selector, part)], selector
    # and capitals are these two looks' alone: every other rule that sets a case is the label hook
    for _media, selector, d in looks_rules():
        if "text-transform" in d and not selector.startswith(TWO_SQUARE):
            assert selector.startswith("[data-look] :is(") and d["text-transform"] == "var(--label-case, none)", selector


def test_a_heading_in_capitals_is_nine_tenths_of_its_size_and_keeps_its_line():
    """Capitals read larger than the words did: each heading set in capitals is about nine tenths of the size Classic's
    sheets give it, to the pixel (--caps-size), and keeps the height its line was built with (--caps-line, written as
    that size times its line height), so nothing under it moves. The order stays: day and page title, section title,
    the smaller heads, then the small labels."""
    sized: Dict[str, Tuple[str, str]] = {}
    for selector, d in shared_rules().items():
        if "--caps-size" in d or "--caps-line" in d:
            assert set(d) == {"--caps-size", "--caps-line"}, (selector, d)
            for part in choices_of(selector):
                assert part not in sized, part
                sized[part] = (d["--caps-size"], d["--caps-line"])
    headings = {re.findall(r"\.[a-z-]+", choice)[-1] for choice in CAPITAL_HEADINGS}       # .page-title, .modal-title
    assert set(sized) == headings, sorted(set(sized) ^ headings)
    for part, (size, line) in sized.items():
        built = built_size(part)
        assert size == f"{(built * 9 + 5) // 10}px", (part, built, size)
        assert re.fullmatch(rf"calc\({built}px \* 1\.\d+\)", line), (part, built, line)
    px = {part: int(size[:-2]) for part, (size, _line) in sized.items()}
    label = float(Sheets(sheet_text()).cascade("blueprint", "light")["--fs-label"].removesuffix("px"))
    assert px[".day-title"] == px[".page-title"] > px[".set-title"] > px[".modal-title"] >= px[".popover-title"] \
        >= px[".ac-cal-title"] > label, px


def test_blueprint_and_pixel_draw_square_check_boxes_at_3_to_1():
    """The browser's own check box is rounded and, at night, gray on these blue and navy cards, so the two square
    looks draw theirs: the size and place app.css gives it, --surface with the field edge, the accent with a mark in
    --on-accent when ticked, a dash when mixed (a dropped task), half strength when it cannot be changed. Edge, fill
    and mark are 3:1 or more on every ground a check box sits on. In a Windows contrast theme the browser draws it."""
    shared = shared_rules()
    box, ticked = shared[CHECK_BOX], shared[CHECK_BOX + ":is(:checked, :indeterminate)"]
    mark, dash = shared[CHECK_BOX + ":is(:checked, :indeterminate)::before"], shared[CHECK_BOX + ":indeterminate::before"]
    assert box["appearance"] == "none" and box["border"].endswith("solid var(--control-edge)"), box
    assert box["background"] == "var(--surface)" and ticked["background"] == "var(--accent)", (box, ticked)
    assert mark["content"] == '""' and mark["border"] == "solid var(--on-accent)" and "rotate(45deg)" in mark["transform"], mark
    assert dash["height"] == "2px" and "rotate" not in dash["transform"], dash
    assert shared[CHECK_BOX + ":disabled"] == {"opacity": "0.5"}
    drawn = {selector: d for selector, d in shared.items() if selector.startswith(CHECK_BOX)}
    assert len(drawn) == 5, sorted(drawn)
    for selector, d in drawn.items():
        if "::before" not in selector:                       # the box itself is not resized or moved
            assert not set(d) & {"width", "height", "margin", "margin-top", "display", "vertical-align", "cursor"}, (selector, d)
    # only these two looks draw a check box (and the sheet has no url( at all: no picture)
    assert not [s for _m, s, _d in looks_rules() if CHECK_BOX in s and not s.startswith(TWO_SQUARE)]
    forced = shared_rules("@media (forced-colors: active)")
    again = forced[CHECK_BOX + ":is(:enabled, :disabled)"]
    assert (again["appearance"], again["border"], again["background"], again["opacity"]) == ("auto", "0", "none", "1"), again
    assert forced[CHECK_BOX + ":is(:checked, :indeterminate)::before"] == {"content": "none"}
    sheets = Sheets(sheet_text())
    for look in ("blueprint", "pixel"):
        for theme in THEMES:
            c = look_colors(sheets, look, theme)
            t = c["t"]
            for name, ground in (("bg", t["bg"]), ("surface", t["surface"]), ("the Radar's tray", c["tray"])):
                assert ratio(t["control-edge"], ground) >= 3, (look, theme, "the edge on " + name)
                assert ratio(t["accent"], ground) >= 3, (look, theme, "a ticked box on " + name)
            assert ratio(t["on-accent"], t["accent"]) >= 3, (look, theme, "the mark on a ticked box")


def test_a_button_that_cannot_be_pressed_reads_so_in_blueprint_and_pixel():
    """At night these two looks fill a primary button with a near-white, and app.css's half strength for a disabled
    button left a pale slab with dark words that read as one to press. There it is quiet instead: --surface-2, muted
    words, the plain edge, at full strength, for a disabled button and for one held back with aria-disabled (Save
    before any edit). Pixel's hard shadow goes from both kinds, in both themes. Also: Blueprint's
    By task rows with no card take the page's plain ground, and Pixel's Add inside a record's note composer stands on
    no shadow of its own."""
    rules = {selector: d for media, selector, d in looks_rules() if not media}
    off = ':is(:disabled, [aria-disabled="true"])'
    quiet = rules[f'{TWO_SQUARE}[data-theme="dark"] .btn.primary{off}']
    assert quiet == {"opacity": "1", "border-color": "var(--border)", "background": "var(--surface-2)",
                     "color": "var(--muted)"}, quiet
    flat = rules[f'[data-look="pixel"] .btn:not(.ghost){off}']
    assert flat == {"border-color": "var(--border)", "box-shadow": "0 0 0 1px var(--border)"}, flat
    add = rules['[data-look="pixel"] .rec-composer .btn:not(.ghost)']
    assert add == {"box-shadow": "0 0 0 1px var(--control-edge)", "transform": "none"}, add
    assert rules['[data-look="blueprint"] .radar-outline > .radar-node:not(:has(> .radar-sub))'] == {"background": "var(--bg)"}
    sheets = Sheets(sheet_text())
    for look in ("blueprint", "pixel"):
        t = look_colors(sheets, look, "dark")["t"]
        assert ratio(t["muted"], t["surface-2"]) >= 4.5, look                 # its words can still be read
        for ground in ("bg", "surface"):                                     # close to the page, far from a filled button
            assert ratio(t["surface-2"], t[ground]) < 1.5 and ratio(t["accent-strong"], t[ground]) >= 4.5, (look, ground)
