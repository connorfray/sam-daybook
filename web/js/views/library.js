// views/library.js: the Library (#/library/vendors and #/library/topics), SPEC 7.3.
//
// Tabs Vendors and Topics; a search box over names and aliases; sort by last activity, name,
// or next date. Each row: name, open tasks, last note date, next date from the feed with its
// label, and the sync dot for vendors. Pin to the sidebar and hide act on hover or focus.
// Without a renewals tracker or contract matrix there is no next date (column or sort), and
// without a Vendors folder no Sync column (state.sources). Vendors has Add vendor: a vendor
// needs no folder (POST /api/categories, kind vendor).

import { h, fmt, plural, nameKey } from "../util.js";
import { iconButton, dot, syncLabel, toast, emptyState, loadFailed, modal } from "../ui.js";
import { state, on, refreshCategories, resolveCategory, sourceSetUp } from "../state.js";
import { get, patch, post } from "../api.js";
import { navigate } from "../router.js";
import { shortDate, badge, keepFocus, pageHeader, button, errorLine, enterSubmits } from "./record.js";
import { nameProblem } from "./people.js";

const SORTS = [
  ["activity", "Last activity"],
  ["name", "Name"],
  ["next", "Next date"],
];

// Remembered for the session, so coming back to the Library keeps the view.
const prefs = { sort: "activity", showHidden: false, q: { vendors: "", topics: "" } };

const byName = (a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" });

/** A renewals tracker or a contract matrix is set up (state.sources), so rows can have a next date. */
function renewalsSetUp() {
  return sourceSetUp("tracker") || sourceSetUp("matrix");
}

function sortRows(rows, sort) {
  const list = rows.slice();
  if (sort === "name") return list.sort(byName);
  if (sort === "next") {
    return list.sort((a, b) => {
      const da = a.next_date ? a.next_date.date : null;
      const db = b.next_date ? b.next_date.date : null;
      if (da !== db) {
        if (!da) return 1;
        if (!db) return -1;
        return da < db ? -1 : 1;
      }
      return byName(a, b);
    });
  }
  return list.sort((a, b) => {
    const da = a.last_note_day || null;
    const db = b.last_note_day || null;
    if (da !== db) {
      if (!da) return 1;
      if (!db) return -1;
      return da > db ? -1 : 1;
    }
    return byName(a, b);
  });
}

function matches(row, q) {
  if (!q) return true;
  const needle = q.toLowerCase();
  return [row.name, ...(row.aliases || [])].some((s) => String(s).toLowerCase().includes(needle));
}

export async function mount(el, params) {
  const tab = params.tab === "topics" ? "topics" : params.tab === "vendors" ? "vendors" : null;
  if (!tab) {
    navigate("#/library/vendors", { replace: true });
    return {};
  }
  const kind = tab === "vendors" ? "vendor" : "topic";
  const noun = tab === "vendors" ? ["vendor", "vendors"] : ["topic", "topics"];
  let rows = [];
  let loaded = false;
  let failed = null;
  let alive = true;
  let seq = 0;
  const subs = [];

  const subtitle = h("span", { class: "lib-count" });
  // Links to the two routes (not ARIA tabs: each one is its own page).
  const tabs = h(
    "nav",
    { class: "tabs", "aria-label": "Library sections" },
    ["vendors", "topics"].map((t) => h("a", {
      class: ["tab", t === tab && "active"],
      href: `#/library/${t}`,
      "aria-current": t === tab ? "page" : null,
      text: t === "vendors" ? "Vendors" : "Topics",
    })),
  );
  const search = h("input", {
    class: "input lib-search",
    type: "search",
    placeholder: `Search ${noun[1]}`,
    "aria-label": `Search ${noun[1]}`,
    value: prefs.q[tab],
    autocomplete: "off",
  });
  // No renewal source, no next dates: no Next date sort either, and one picked earlier sorts by last activity
  const sorts = SORTS.filter(([value]) => value !== "next" || renewalsSetUp());
  const sortBy = () => (sorts.some(([value]) => value === prefs.sort) ? prefs.sort : "activity");
  const sort = h(
    "select",
    { class: "select", "aria-label": "Sort by", value: sortBy() },
    sorts.map(([value, label]) => h("option", { value, text: label })),
  );
  const hidden = h("input", { type: "checkbox", checked: prefs.showHidden, id: "lib-hidden" });
  const listEl = h("div", { class: "lib-list" });
  // Before the tabs, so the tabs stay where they are on Topics, which has no such button
  const addBtn = tab === "vendors" ? button("Add vendor", () => openAdd(), { primary: true, icon: "plus" }) : null;

  const page = h(
    "div",
    { class: "page lib" },
    pageHeader("Library", subtitle, ...[addBtn, tabs].filter(Boolean)),
    h(
      "div",
      { class: "toolbar lib-toolbar" },
      search,
      h("label", { class: "lib-sort meta" }, h("span", { text: "Sort" }), sort),
      h("span", { class: "spacer" }),
      h("label", { class: "pg-check-label meta", htmlFor: "lib-hidden" }, hidden, h("span", { text: "Show hidden" })),
    ),
    listEl,
  );
  el.append(page);

  search.addEventListener("input", () => {
    prefs.q[tab] = search.value;
    render();
  });
  search.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && search.value) {
      e.preventDefault();
      search.value = "";
      prefs.q[tab] = "";
      render();
    }
  });
  sort.addEventListener("change", () => {
    prefs.sort = sort.value;
    render();
  });
  hidden.addEventListener("change", () => {
    prefs.showHidden = hidden.checked;
    load();
  });

  async function load() {
    const mine = ++seq;
    try {
      const r = await get("/api/library", { kind, include_hidden: prefs.showHidden });
      if (!alive || mine !== seq) return;
      rows = (r && r.items) || [];
      failed = null;
    } catch (err) {
      if (!alive || mine !== seq) return;
      failed = err;
    }
    loaded = true;
    render();
  }

  function updateSubtitle(shown) {
    const total = rows.filter((r) => !r.hidden).length;
    const hiddenCount = state.categories.filter((c) => c.kind === kind && c.hidden).length;
    let text = plural(total, noun[0], noun[1]);
    if (hiddenCount) text += `, ${hiddenCount} hidden`;
    if (prefs.q[tab] && shown !== rows.length) text += `, ${shown} shown`;
    subtitle.textContent = text;
  }

  function render() {
    keepFocus(listEl, draw);
  }

  function draw() {
    if (!loaded) return;
    if (failed) {
      listEl.replaceChildren(loadFailed(`The ${noun[1]}`, failed, () => load()));
      subtitle.textContent = "";
      return;
    }
    const q = prefs.q[tab].trim();
    const shown = sortRows(rows.filter((r) => matches(r, q)), sortBy());
    updateSubtitle(shown.length);
    if (!rows.length) {
      listEl.replaceChildren(emptyState(tab === "vendors"
        ? "No vendors yet. Click Add vendor, or set a Vendors folder in Settings, Paths, to list one vendor per subfolder."
        : "No topics yet. Type @ and a new name in any note to create one."));
      return;
    }
    if (!shown.length) {
      listEl.replaceChildren(emptyState(`No ${noun[1]} match "${q}".`));
      return;
    }
    const vendors = kind === "vendor";
    const cols = { next: renewalsSetUp(), sync: vendors && sourceSetUp("vendors") };
    const head = h("tr", {},
      h("th", { scope: "col", text: "Name" }),
      h("th", { scope: "col", class: "num", text: "Open tasks" }),
      h("th", { scope: "col", text: "Last note" }),
      cols.next ? h("th", { scope: "col", text: "Next date" }) : null,
      cols.sync ? h("th", { scope: "col", class: "lib-sync-col", text: "Sync" }) : null,
      h("th", { scope: "col", class: "lib-actions-col" }, h("span", { class: "sr-only", text: "Actions" })));
    listEl.replaceChildren(h("div", { class: "lib-table-wrap" }, h(
      "table",
      { class: ["table", "lib-table", vendors ? "is-vendors" : "is-topics"] },
      h("thead", {}, head),
      h("tbody", {}, shown.map((r) => rowEl(r, cols))),
    )));
  }

  /** One table row; cols says which of the Next date and Sync columns show. */
  function rowEl(r, cols) {
    const href = `#/category/${r.id}`;
    const next = r.next_date;
    // Badges sit under the name (with the aliases), so the name column stays narrow on 1280 px windows.
    const badges = [r.hidden ? badge("Hidden") : null, r.folder_missing ? badge("Folder missing", "danger") : null].filter(Boolean);
    const nameCell = h("td", {}, h(
      "div",
      { class: "lib-name-cell" },
      h("span", { class: `cat-dot cat-${Number(r.color) || 0}`, "aria-hidden": "true" }),
      h(
        "div",
        { class: "lib-name-wrap" },
        h("a", { class: "lib-name", href, text: r.name }),
        r.aliases && r.aliases.length ? h("span", { class: "lib-aliases", text: r.aliases.join(", ") }) : null,
        badges.length ? h("span", { class: "lib-badges" }, badges) : null,
      ),
    ));
    const nextCell = h("td", { class: "lib-next" });
    if (next) {
      nextCell.title = [next.title, `${next.label} ${fmt.date(next.date)}`].filter(Boolean).join(": ");
      nextCell.append(
        h("span", { class: "lib-next-date", text: shortDate(next.date) }),
        h("span", { class: "lib-next-label", text: next.label }),
        ...(next.flags || []).map((f) => badge(f, "warn")),
      );
    } else {
      nextCell.append(h("span", { class: "muted", text: "None" }));
    }
    const pin = iconButton("pin", `Pin ${r.name} to the sidebar`, () => togglePin(r), { small: true, cls: r.pinned && "is-on" });
    pin.setAttribute("aria-pressed", r.pinned ? "true" : "false");
    pin.dataset.fk = `pin-${r.id}`;
    const hide = iconButton(r.hidden ? "eye" : "eye-off", r.hidden ? `Show ${r.name} in the Library` : `Hide ${r.name}`, () => toggleHidden(r), { small: true });
    hide.dataset.fk = `hide-${r.id}`;
    const tr = h(
      "tr",
      { class: ["lib-row", r.hidden && "is-hidden"], dataset: { categoryId: r.id } },
      nameCell,
      h("td", { class: ["num", !r.open_tasks && "muted"], text: String(r.open_tasks || 0) }),
      h("td", { class: !r.last_note_day ? "muted" : null, text: r.last_note_day ? shortDate(r.last_note_day) : "None", title: r.last_note_day ? fmt.date(r.last_note_day) : null }),
      cols.next ? nextCell : null,
      cols.sync ? h("td", { class: "lib-sync-col" }, r.sync_status ? dot(r.sync_status) : h("span", { class: "sr-only", text: syncLabel("none") })) : null,
      h("td", { class: "lib-actions-col" }, h("div", { class: "lib-actions" }, pin, hide)),
    );
    tr.addEventListener("click", (e) => {
      if (e.target.closest("a, button, input, select")) return;
      navigate(href);
    });
    return tr;
  }

  async function patchRow(r, body) {
    try {
      const updated = await patch(`/api/categories/${r.id}`, body);
      for (const key of Object.keys(body)) r[key] = updated && key in updated ? updated[key] : body[key];
    } catch {
      return false;
    }
    refreshCategories().catch(() => {});
    return true;
  }

  async function togglePin(r) {
    const pinned = !r.pinned;
    if (!(await patchRow(r, { pinned }))) return;
    render();
    toast(pinned ? `Pinned ${r.name} to the sidebar.` : `Unpinned ${r.name}.`);
  }

  async function toggleHidden(r) {
    const hide = !r.hidden;
    const button = document.activeElement;
    const hadFocus = Boolean(button && listEl.contains(button));
    const shownBefore = Array.from(listEl.querySelectorAll(".lib-row")).map((tr) => Number(tr.dataset.categoryId));
    if (!(await patchRow(r, { hidden: hide }))) return;
    const removed = hide && !prefs.showHidden;
    if (removed) rows = rows.filter((x) => x !== r);
    render();
    if (removed && hadFocus) {
      // The row is gone: keep the keyboard in the list, on the row that took its place (or the search box).
      const names = listEl.querySelectorAll(".lib-row a.lib-name");
      const index = Math.max(0, shownBefore.indexOf(Number(r.id)));
      const next = names[Math.min(index, names.length - 1)];
      (next || search).focus({ preventScroll: false });
    }
    toast(hide ? `${r.name} is hidden from the Library.` : `${r.name} shows in the Library again.`, {
      actions: hide ? [{
        label: "Undo",
        onClick: async () => {
          if (await patchRow(r, { hidden: false })) load();
        },
      }] : [],
    });
  }

  /** Add vendor: a name, then a vendor with no folder (a Rescan of a folder with that name, or Remap folder, links one). */
  function openAdd() {
    const input = h("input", {
      class: "input", id: "lib-add-name", type: "text", maxlength: "120", autocomplete: "off", spellcheck: "false",
    });
    const err = errorLine();
    const form = h("form", { class: "pg-form", novalidate: true },
      h("div", { class: "field" }, h("label", { htmlFor: "lib-add-name", text: "Name" }), input), err.el);
    const dlg = modal({
      title: "Add vendor",
      body: form,
      actions: [
        { label: "Cancel", ghost: true },
        {
          label: "Add vendor",
          primary: true,
          onClick: async () => {
            const name = input.value.trim();
            const problem = nameProblem(name);
            if (problem) {
              err.show(problem);
              input.focus();
              return false;
            }
            let cat;
            try {
              cat = await post("/api/categories", { name, kind: "vendor" }, { quiet: true });
            } catch (e) {
              err.show(e.status === 409 ? nameTaken(name, e) : e.message || "The vendor could not be added.");
              input.focus();
              return false;
            }
            toast(`Added ${cat.name}.`, {
              kind: "success",
              actions: [{ label: "Open", onClick: () => navigate(`#/category/${cat.id}`) }],
            });
            refreshCategories().catch(() => {});
            load();
            return true;
          },
        },
      ],
    });
    enterSubmits(form, dlg);
  }

  /** Why Add vendor refused a name (409): a topic with that name can become a vendor in Settings instead. */
  function nameTaken(name, err) {
    const c = resolveCategory(name);
    if (!c || nameKey(c.name) !== nameKey(name)) return err.message || `${name} is already used.`;   // an alias
    return c.kind === "topic"
      ? `${c.name} is already a topic. To make it a vendor, set its Kind to Vendor in Settings, Categories.`
      : `${c.name} is already a vendor.`;
  }

  subs.push(on("categories-changed", () => {
    // Keep names, colors, and flags in step with changes made elsewhere (the sidebar, Settings).
    let changed = false;
    for (const r of rows) {
      const c = state.categories.find((x) => Number(x.id) === Number(r.id));
      if (!c) continue;
      for (const key of ["name", "aliases", "color", "pinned", "hidden", "folder_missing"]) {
        if (JSON.stringify(r[key]) !== JSON.stringify(c[key])) {
          r[key] = c[key];
          changed = true;
        }
      }
    }
    if (changed) render();
  }));
  subs.push(on("tasks-changed", () => load()));

  await load();
  return {
    unmount() {
      alive = false;
      subs.forEach((off) => off());
    },
  };
}

