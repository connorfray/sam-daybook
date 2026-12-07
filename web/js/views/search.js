// views/search.js: full-text search (#/search?q=...), SPEC 7.6.
//
// The input is focused on mount. Filters: category, from, to, open tasks only. Results are
// grouped Notes, Tasks, Categories, People, with the time the server took. Snippets are
// server HTML (escaped text plus <mark>); snippetNode keeps only text and <mark>. The query
// and filters live in the hash (replaceState), so Back returns to the same results.

import { h, fmt, plural, debounce } from "../util.js";
import { icon, catChip, datePicker, emptyState } from "../ui.js";
import { state, on } from "../state.js";
import { get } from "../api.js";
import { button, badge, sectionHead, snippetNode, taskRow, jumpTo, dayHref, pageHeader } from "./record.js";

const byName = (a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" });

export async function mount(el, params, query) {
  const f = {
    q: query.q || "",
    category: /^\d+$/.test(query.category || "") ? query.category : "",
    from: /^\d{4}-\d{2}-\d{2}$/.test(query.from || "") ? query.from : "",
    to: /^\d{4}-\d{2}-\d{2}$/.test(query.to || "") ? query.to : "",
    open: query.open === "1",
  };
  let seq = 0;
  let alive = true;
  const subs = [];

  const input = h("input", {
    class: "input search-input srch-input",
    type: "search",
    placeholder: "Search notes, tasks, vendors, topics, and people",
    "aria-label": "Search",
    value: f.q,
    autocomplete: "off",
    spellcheck: "false",
  });
  const category = h("select", { class: "select srch-cat", "aria-label": "Category" });
  const fromBtn = dateFilter("from", "From");
  const toBtn = dateFilter("to", "To");
  const open = h("input", { type: "checkbox", id: "srch-open", checked: f.open });
  const clear = button("Clear filters", () => {
    f.category = "";
    f.from = "";
    f.to = "";
    f.open = false;
    category.value = "";
    open.checked = false;
    paintFilters();
    run();
    input.focus();
  }, { ghost: true });
  const status = h("p", { class: "srch-status meta", "aria-live": "polite" });
  const results = h("div", { class: "srch-results" });

  el.append(h(
    "div",
    { class: "page srch" },
    pageHeader("Search", null),
    h("div", { class: "srch-box" }, icon("search", { cls: "srch-icon" }), input),
    h(
      "div",
      { class: "toolbar srch-filters", role: "group", "aria-label": "Filters" },
      category,
      fromBtn,
      toBtn,
      h("label", { class: "pg-check-label meta", htmlFor: "srch-open" }, open, h("span", { text: "Open tasks only" })),
      h("span", { class: "spacer" }),
      clear,
    ),
    status,
    results,
  ));

  function fillCategories() {
    const current = f.category;
    category.replaceChildren(
      h("option", { value: "", text: "All categories" }),
      ...state.categories.slice().sort(byName).map((c) => h("option", { value: String(c.id), text: c.name })),
    );
    category.value = current && state.categories.some((c) => String(c.id) === current) ? current : "";
    f.category = category.value;
  }

  function dateFilter(which, label) {
    const btn = h("button", { type: "button", class: "btn small srch-date", "aria-haspopup": "dialog" });
    btn.addEventListener("click", () => {
      datePicker(btn, {
        value: f[which] || null,
        allowClear: true,
        label: `${label} date`,
        onPick: (iso) => {
          f[which] = iso || "";
          if (f.from && f.to && f.from > f.to) {
            if (which === "from") f.to = f.from;
            else f.from = f.to;
          }
          paintFilters();
          run();
        },
      });
    });
    return btn;
  }

  function paintFilters() {
    for (const [btn, which, label] of [[fromBtn, "from", "From"], [toBtn, "to", "To"]]) {
      const value = f[which] ? fmt.date(f[which]) : "Any date";
      // its name is the shown text, "From: Any date" (WCAG 2.5.3); the icon is hidden from screen readers
      btn.replaceChildren(icon("calendar", { size: 14 }), h("span", { text: `${label}: ${value}` }));
      btn.classList.toggle("is-set", Boolean(f[which]));
    }
    clear.hidden = !(f.category || f.from || f.to || f.open);
  }

  function syncHash() {
    const qs = new URLSearchParams();
    if (f.q) qs.set("q", f.q);
    if (f.category) qs.set("category", f.category);
    if (f.from) qs.set("from", f.from);
    if (f.to) qs.set("to", f.to);
    if (f.open) qs.set("open", "1");
    const s = qs.toString();
    const hash = s ? `#/search?${s}` : "#/search";
    if (location.hash !== hash) history.replaceState(null, "", hash);
  }

  async function run() {
    const mine = ++seq;
    syncHash();
    const q = f.q.trim();
    if (!q) {
      status.textContent = "";
      results.replaceChildren(emptyState('Type to search. Quotes match a phrase, like "order form".'));
      return;
    }
    status.textContent = "Searching.";
    let r;
    try {
      r = await get("/api/search", {
        q,
        category: f.category || null,
        from: f.from || null,
        to: f.to || null,
        open_only: f.open,
      });
    } catch (err) {
      if (!alive || mine !== seq) return;
      status.textContent = "";
      results.replaceChildren(emptyState(`Search could not run. ${err.message || ""}`.trim()));
      return;
    }
    if (!alive || mine !== seq) return;
    render(r, q);
  }
  const runSoon = debounce(run, 120);   // searching takes a few ms; 120 ms keeps one request per pause in typing

  function took(ms) {
    const n = Number(ms);
    if (!Number.isFinite(n)) return "";
    return n < 10 ? `${n.toFixed(1)} ms` : `${Math.round(n)} ms`;
  }

  function render(r, q) {
    const notes = r.notes || [];
    const tasks = r.tasks || [];
    const cats = r.categories || [];
    const people = r.people || [];
    const total = notes.length + tasks.length + cats.length + people.length;
    status.textContent = total
      ? `${plural(total, "result")} in ${took(r.took_ms)}`
      : `No results for "${q}".`;
    if (!total) {
      results.replaceChildren(emptyState(f.category || f.from || f.to || f.open
        ? "Nothing matches with these filters. Clear them to search everything."
        : "Try fewer words or a different spelling."));
      return;
    }
    const groups = [];
    if (notes.length) {
      groups.push(h(
        "section",
        { class: "section srch-group", "aria-label": "Notes" },
        sectionHead("Notes", notes.length),
        h("ul", { class: "srch-notes" }, notes.map((n) => noteRow(n))),
      ));
    }
    if (tasks.length) {
      groups.push(h(
        "section",
        { class: "section srch-group", "aria-label": "Tasks" },
        sectionHead("Tasks", tasks.length),
        // The task's own text with the query's words marked: the server snippet comes from the search index,
        // which spells due dates in ISO and repeats the waiting person (both shown as chips on the row).
        h("ul", { class: "pg-tasks" }, tasks.map((t) => taskRow(t, { mark: q }))),
      ));
    }
    if (cats.length) {
      groups.push(h(
        "section",
        { class: "section srch-group", "aria-label": "Categories" },
        sectionHead("Categories", cats.length),
        h("ul", { class: "list" }, cats.map((c) => h("li", {}, h(
          "a",
          { class: "list-row srch-cat-row", href: `#/category/${c.id}` },
          h("span", { class: `cat-dot cat-${Number(c.color) || 0}`, "aria-hidden": "true" }),
          h("span", { class: "srch-cat-name", text: c.name }),
          h("span", { class: "meta", text: [c.kind === "vendor" ? "Vendor" : "Topic", (c.aliases || []).length ? `also ${c.aliases.join(", ")}` : null].filter(Boolean).join(", ") }),
          c.hidden ? badge("Hidden") : null,
        )))),
      ));
    }
    if (people.length) {
      groups.push(h(
        "section",
        { class: "section srch-group", "aria-label": "People" },
        sectionHead("People", people.length),
        h("ul", { class: "list" }, people.map((p) => h("li", {}, h(
          "a",
          { class: ["list-row", "srch-person-row", p.active === false && "is-inactive"], href: `#/person/${p.id}` },
          h("span", { class: "srch-person-name", text: p.name }),
          h("span", { class: "meta", text: [p.role, p.org].filter(Boolean).join(", ") }),
          p.active === false ? badge("Inactive", "warn") : null,
        )))),
      ));
    }
    results.replaceChildren(...groups);
  }

  function noteRow(n) {
    const chips = (n.categories || []).map((id) => state.categories.find((c) => Number(c.id) === Number(id))).filter(Boolean);
    return h("li", {}, h(
      "a",
      {
        class: "srch-hit",
        href: dayHref(n.day, n.block_id),
        title: `Jump to ${fmt.date(n.day)}`,
        onClick: (e) => {
          if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
          e.preventDefault();
          jumpTo(n.day, n.block_id);
        },
      },
      h(
        "span",
        { class: "srch-hit-meta" },
        h("span", { class: "srch-hit-date", text: fmt.date(n.day) }),
        chips.slice(0, 3).map((c) => catChip(c)),
        n.eff_private ? icon("lock", { size: 13, label: "Private", cls: "pg-lock" }) : null,
      ),
      h("span", { class: ["srch-snippet", n.kind === "heading" && "is-heading"] }, snippetNode(n.snippet)),
    ));
  }

  input.addEventListener("input", () => {
    f.q = input.value;
    runSoon();
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.isComposing) {
      e.preventDefault();
      runSoon.cancel();
      run();
    } else if (e.key === "ArrowDown") {
      const first = results.querySelector("a[href], input");
      if (first) {
        e.preventDefault();
        first.focus();
      }
    }
  });
  category.addEventListener("change", () => {
    f.category = category.value;
    paintFilters();
    run();
  });
  open.addEventListener("change", () => {
    f.open = open.checked;
    paintFilters();
    run();
  });
  subs.push(on("categories-changed", fillCategories));

  fillCategories();
  paintFilters();
  input.focus();
  if (f.q) input.select();
  await run();
  return {
    unmount() {
      alive = false;
      runSoon.cancel();
      subs.forEach((off) => off());
    },
  };
}
