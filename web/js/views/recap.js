// views/recap.js: the weekly recap (#/recap), SPEC 11.
//
// Range defaults to Monday of this week through today; any range can be picked. Include
// private is off by default. Sections come from GET /api/recap in order, each with a count.
// Copy plain text (Outlook and Teams), Copy Markdown, and Save to Recaps (shows the path).

import { h, fmt, addDays, weekStart } from "../util.js";
import { icon, iconButton, datePicker, toast, emptyState } from "../ui.js";
import { on } from "../state.js";
import { get, post } from "../api.js";
import { todayIso, button, badge, copyWithToast, pageHeader, setBusy } from "./record.js";

export async function mount(el) {
  const today = todayIso();
  // Every visit starts at the default: Monday of this week through today, private excluded.
  const range = { start: weekStart(today), end: today, includePrivate: false };
  let data = null;
  let seq = 0;
  let alive = true;
  const subs = [];

  const subtitle = h("span");
  const startBtn = dateButton("start");
  const endBtn = dateButton("end");
  const priv = h("input", { type: "checkbox", id: "recap-private", checked: range.includePrivate });
  const copyPlain = button("Copy plain text", () => data && copyWithToast(data.text, "Copied as plain text."), { icon: "copy" });
  const copyMd = button("Copy Markdown", () => data && copyWithToast(data.markdown, "Copied as Markdown."), { icon: "copy" });
  const save = button("Save to Recaps", () => saveRecap(), { icon: "save", primary: true });
  const saved = h("div", { class: "recap-saved", "aria-live": "polite" });
  const out = h("div", { class: "recap-out", "aria-busy": "true" });

  el.append(h(
    "div",
    { class: "page recap" },
    pageHeader("Recap", subtitle),
    h(
      "div",
      { class: "toolbar recap-range" },
      startBtn,
      h("span", { class: "meta", text: "to" }),
      endBtn,
      button("This week", () => setRange(weekStart(todayIso()), todayIso()), { ghost: true }),
      button("Last week", () => {
        const monday = addDays(weekStart(todayIso()), -7);
        setRange(monday, addDays(monday, 6));
      }, { ghost: true }),
      h("span", { class: "spacer" }),
      h("label", { class: "pg-check-label meta", htmlFor: "recap-private" }, priv, h("span", { text: "Include private" })),
    ),
    h("div", { class: "toolbar recap-actions" }, copyPlain, copyMd, save),
    saved,
    out,
  ));

  priv.addEventListener("change", () => {
    range.includePrivate = priv.checked;
    load();
  });

  function dateButton(which) {
    const btn = h("button", { type: "button", class: "btn small recap-date", "aria-haspopup": "dialog" });
    btn.addEventListener("click", () => {
      datePicker(btn, {
        value: range[which],
        label: which === "start" ? "Start date" : "End date",
        onPick: (iso) => {
          if (!iso) return;
          if (which === "start") setRange(iso, iso > range.end ? iso : range.end);
          else setRange(iso < range.start ? iso : range.start, iso);
        },
      });
    });
    return btn;
  }

  function paintRange() {
    for (const [btn, which, label] of [[startBtn, "start", "Start date"], [endBtn, "end", "End date"]]) {
      btn.replaceChildren(icon("calendar", { size: 14 }), h("span", { text: fmt.date(range[which]) }));
      btn.setAttribute("aria-label", `${label}, ${fmt.date(range[which])}`);
    }
  }

  function setRange(start, end) {
    range.start = start;
    range.end = end;
    load();
  }

  async function load() {
    const mine = ++seq;
    paintRange();
    saved.replaceChildren();
    out.setAttribute("aria-busy", "true");
    for (const b of [copyPlain, copyMd, save]) setBusy(b, true);
    let next;
    try {
      next = await get("/api/recap", { start: range.start, end: range.end, include_private: range.includePrivate });
    } catch (err) {
      if (!alive || mine !== seq) return;
      data = null;
      out.replaceChildren(emptyState(`The recap could not load. ${err.message || ""}`.trim()));
      out.setAttribute("aria-busy", "false");
      return;
    }
    if (!alive || mine !== seq) return;
    data = next;
    render();
  }

  function render() {
    subtitle.textContent = `${fmt.date(data.start || range.start)} to ${fmt.date(data.end || range.end)}`;
    for (const b of [copyPlain, copyMd, save]) setBusy(b, false);
    out.setAttribute("aria-busy", "false");
    const sections = data.sections || [];
    if (!sections.length) {
      out.replaceChildren(emptyState("Nothing to recap for these dates."));
      return;
    }
    out.replaceChildren(...sections.map((s) => h(
      "section",
      { class: "section recap-section", dataset: { key: s.key } },
      h("h2", { class: "section-title" }, s.title, badge(String(s.count ?? 0), "pg-count")),
      (s.groups || []).length
        ? (s.groups || []).map((g) => h(
          "div",
          { class: "recap-group" },
          g.name ? h("h3", { class: "recap-group-name", text: g.name }) : null,
          h("ul", { class: "recap-lines" }, (g.lines || []).map((line) => h("li", { text: line }))),
        ))
        : h("p", { class: "recap-none muted", text: "None" }),
    )));
  }

  async function saveRecap() {
    setBusy(save, true);
    let r;
    try {
      r = await post("/api/recap/save", { start: range.start, end: range.end, include_private: range.includePrivate });
    } catch {
      setBusy(save, false);
      return;
    }
    setBusy(save, false);
    if (!alive) return;
    const path = r && r.path ? String(r.path) : "";
    saved.replaceChildren(
      icon("circle-check", { cls: "recap-saved-icon" }),
      h("span", { text: path ? "Saved to " : "Saved to Recaps." }),
      h("span", { class: "mono recap-path", text: path }),
    );
    if (path) saved.append(iconButton("copy", "Copy the file path", () => copyWithToast(path, "Path copied."), { small: true }));
    toast("Saved to Recaps.", { kind: "success" });
  }

  subs.push(on("tasks-changed", () => load()));

  await load();
  return {
    unmount() {
      alive = false;
      subs.forEach((off) => off());
    },
  };
}
