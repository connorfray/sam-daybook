// views/people.js: the People list (#/people), SPEC 10.
//
// Search over name, role, and org; a side filter (the internal side, Vendor, Reseller); inactive people
// sort last. Add person opens a short form (POST /api/people). Reload people from files re-reads
// the people table and the matrix Contacts sheet without overwriting manual edits; it shows only
// while a people file or a contract matrix is set up (state.sources).
// The internal side is Internal in every answer and request (people.SIDES) and shows as the organization named in
// Settings, or as Internal while none is set (sideLabel).

import { h, plural } from "../util.js";
import { catChip, menu, iconButton, modal, toast, emptyState } from "../ui.js";
import { state, on, catById, refreshPeople, sourceSetUp } from "../state.js";
import { post } from "../api.js";
import { navigate } from "../router.js";
import { badge, button, errorLine, keepFocus, pageHeader, enterSubmits } from "./record.js";

export const INTERNAL_SIDE = "Internal";
const SIDES = [INTERNAL_SIDE, "Vendor", "Reseller"];
const prefs = { q: "", side: "" };

/** A side as the screens show it: Internal as the organization named in Settings, or as Internal while none is set
 *  (people.side_label); Vendor and Reseller as they are. */
export function sideLabel(side) {
  if (side !== INTERNAL_SIDE) return side;
  return String(state.settings.organization_name || "").trim().split(/\s+/).join(" ") || INTERNAL_SIDE;
}
// Reload people from files read neither file (people.seed sources_read 0, no warning): the one toast
const NO_PEOPLE_FILES = "No people loaded: no people file or contract matrix is set up. Add people by hand, or set the "
  + "files in Settings, Paths.";

const byName = (a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base" });

export function sortPeople(list) {
  return list.slice().sort((a, b) => (a.active === false) - (b.active === false) || byName(a, b));
}

function matches(p, q) {
  if (!q) return true;
  const needle = q.toLowerCase();
  return [p.name, p.role, p.org].some((s) => s && String(s).toLowerCase().includes(needle));
}

/**
 * Person form fields (shared with person.js). Returns {el, values(), focus()}.
 * values() gives {name, role, org, side, email, vendor_category_id, notes} with blanks as null.
 */
export function personForm(person = {}, idPrefix = "pf") {
  const field = (key, label, control) => h("div", { class: "field" }, h("label", { htmlFor: `${idPrefix}-${key}`, text: label }), control);
  const text = (key, opts = {}) => h(opts.multiline ? "textarea" : "input", {
    class: "input",
    id: `${idPrefix}-${key}`,
    type: opts.multiline ? null : opts.type || "text",
    rows: opts.multiline ? "3" : null,
    value: person[key] == null ? "" : String(person[key]),
    autocomplete: "off",
    spellcheck: opts.spell ? "true" : "false",
    maxlength: key === "name" ? "120" : null,
  });
  const inputs = {
    name: text("name"),
    role: text("role", { spell: true }),
    org: text("org", { spell: true }),
    email: text("email", { type: "email" }),
    notes: text("notes", { multiline: true, spell: true }),
  };
  const side = h(
    "select",
    { class: "select", id: `${idPrefix}-side`, value: person.side || "" },
    h("option", { value: "", text: "Not set" }),
    SIDES.map((s) => h("option", { value: s, text: sideLabel(s) })),
  );
  const vendors = state.categories.filter((c) => c.kind === "vendor").sort(byName);
  // The seed can link a person to a topic (the Contacts vendor matched a topic name): keep that link as an
  // option, so saving another field never clears it (SPEC 10: never overwrite what was not edited).
  const linked = person.vendor_category_id == null ? null : Number(person.vendor_category_id);
  const extra = linked != null && !vendors.some((c) => Number(c.id) === linked)
    ? h("option", { value: String(linked), text: (() => {
      const c = state.categories.find((x) => Number(x.id) === linked);
      return c ? `${c.name} (${c.kind === "topic" ? "topic" : "vendor"})` : `Category ${linked}`;
    })() })
    : null;
  const vendor = h(
    "select",
    { class: "select", id: `${idPrefix}-vendor`, value: linked == null ? "" : String(linked) },
    h("option", { value: "", text: "None" }),
    extra,
    vendors.map((c) => h("option", { value: String(c.id), text: c.name })),
  );
  const el = h(
    "div",
    { class: "pg-form-grid" },
    field("name", "Name", inputs.name),
    field("role", "Role", inputs.role),
    field("org", "Org", inputs.org),
    field("side", "Side", side),
    field("email", "Email", inputs.email),
    field("vendor", "Linked vendor", vendor),
    h("div", { class: "field pg-span-2" }, h("label", { htmlFor: `${idPrefix}-notes`, text: "Notes" }), inputs.notes),
  );
  const blank = (v) => {
    const s = String(v ?? "").trim();
    return s === "" ? null : s;
  };
  return {
    el,
    focus: () => inputs.name.focus(),
    values: () => ({
      name: String(inputs.name.value || "").trim(),
      role: blank(inputs.role.value),
      org: blank(inputs.org.value),
      side: side.value || null,
      email: blank(inputs.email.value),
      vendor_category_id: vendor.value ? Number(vendor.value) : null,
      notes: blank(inputs.notes.value),
    }),
  };
}

/** Name check that mirrors parse.valid_name: 1 to 120 characters, no brackets or line breaks. */
export function nameProblem(name) {
  if (!name) return "Type a name.";
  if (name.length > 120) return "Names can have up to 120 characters.";
  if (/[\[\]\n\r]/.test(name)) return "Names cannot contain square brackets.";
  return null;
}

export async function mount(el) {
  let people = sortPeople(state.people || []);
  let alive = true;
  const subs = [];

  const subtitle = h("span");
  const search = h("input", {
    class: "input ppl-search",
    type: "search",
    placeholder: "Search name, role, or org",
    "aria-label": "Search people by name, role, or org",
    value: prefs.q,
    autocomplete: "off",
  });
  const side = h(
    "select",
    { class: "select", "aria-label": "Side", value: prefs.side },
    h("option", { value: "", text: "All sides" }),
    SIDES.map((s) => h("option", { value: s, text: sideLabel(s) })),
  );
  const addBtn = button("Add person", () => openAdd(), { primary: true, icon: "user-plus" });
  const more = iconButton("more-horizontal", "More people actions", (e) => menu(e.currentTarget, [
    { label: "Reload people from files", icon: "refresh-cw", onSelect: refreshSeed },
  ], { placement: "bottom-end", label: "People actions" }));
  more.setAttribute("aria-haspopup", "menu");
  more.hidden = !sourceSetUp("people_seed") && !sourceSetUp("matrix");   // its one item needs a file to read
  const listEl = h("div", { class: "ppl-list" });

  el.append(h(
    "div",
    { class: "page ppl" },
    pageHeader("People", subtitle, addBtn, more),
    h("div", { class: "toolbar" }, search, side),
    listEl,
  ));

  search.addEventListener("input", () => {
    prefs.q = search.value;
    render();
  });
  search.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && search.value) {
      e.preventDefault();
      search.value = "";
      prefs.q = "";
      render();
    }
  });
  side.addEventListener("change", () => {
    prefs.side = side.value;
    render();
  });

  function render(flashId) {
    keepFocus(listEl, () => draw(flashId));
  }

  function draw(flashId) {
    const q = prefs.q.trim();
    const shown = people.filter((p) => matches(p, q) && (!prefs.side || p.side === prefs.side));
    const inactive = people.filter((p) => p.active === false).length;
    subtitle.textContent = `${plural(people.length, "person", "people")}${inactive ? `, ${inactive} inactive` : ""}`;
    if (!people.length) {
      listEl.replaceChildren(emptyState("No people yet. Click Add person, or type wait: and a name in a task to add someone as you go."));
      return;
    }
    if (!shown.length) {
      listEl.replaceChildren(emptyState(q ? `No people match "${q}".` : "No people on that side."));
      return;
    }
    listEl.replaceChildren(h("ul", { class: "list ppl-rows" }, shown.map((p) => {
      const vendor = p.vendor_category_id != null ? catById(p.vendor_category_id) : null;
      const sub = [p.role, p.org].filter(Boolean).join(", ");
      const row = h(
        "li",
        {},
        h(
          "a",
          {
            class: ["list-row", "ppl-row", p.active === false && "is-inactive", flashId === p.id && "flash"],
            href: `#/person/${p.id}`,
            dataset: { personId: p.id, fk: `person-${p.id}` },
          },
          h("span", { class: "ppl-avatar", "aria-hidden": "true", text: initials(p.name) }),
          h("span", { class: "ppl-text" }, h("span", { class: "ppl-name", text: p.name }), sub ? h("span", { class: "ppl-sub", text: sub }) : null),
          h("span", { class: "spacer" }),
          vendor ? catChip(vendor) : null,
          p.side ? badge(sideLabel(p.side)) : null,
          p.active === false ? badge("Inactive", "warn") : null,
        ),
      );
      return row;
    })));
  }

  async function reload(flashId) {
    try {
      people = sortPeople(await refreshPeople());
    } catch {
      // keep the list from state
    }
    if (alive) render(flashId);
  }

  function openAdd() {
    const form = personForm({}, "add");
    const err = errorLine();
    const wrap = h("form", { class: "pg-form", novalidate: true }, form.el, err.el);
    const dlg = modal({
      title: "Add person",
      body: wrap,
      className: "pg-modal-wide",
      actions: [
        { label: "Cancel", ghost: true },
        {
          label: "Add person",
          primary: true,
          onClick: async () => {
            const v = form.values();
            const problem = nameProblem(v.name);
            if (problem) {
              err.show(problem);
              form.focus();
              return false;
            }
            let person;
            try {
              person = await post("/api/people", { ...v, active: true }, { quiet: true });
            } catch (e) {
              err.show(e.status === 409 ? `${v.name} is already in People.` : e.message || "The person could not be added.");
              return false;
            }
            toast(`Added ${person.name}.`, {
              kind: "success",
              actions: [{ label: "Open", onClick: () => navigate(`#/person/${person.id}`) }],
            });
            reload(person.id);
            return true;
          },
        },
      ],
    });
    enterSubmits(wrap, dlg);
    form.focus();
  }

  async function refreshSeed() {
    let r;
    try {
      r = await post("/api/people/refresh-seed", {});
    } catch {
      return;
    }
    const warnings = (r && r.warnings) || [];
    if (r && r.sources_read === 0 && !warnings.length) {
      // Nothing to read (the files were cleared since the page drew): one toast, not "0 added"
      toast(NO_PEOPLE_FILES, { kind: "warn" });
    } else if (r && (typeof r.added === "number" || typeof r.updated === "number")) {
      // A file that is set but could not be read says so in its warning; "0 added" would only add noise
      if (r.sources_read !== 0) {
        toast(`People refreshed: ${r.added || 0} added, ${r.updated || 0} updated. Your edits were kept.`, { kind: "success" });
      }
      for (const w of warnings) toast(w, { kind: "warn" });
    } else {
      toast("People refresh started. Your edits are kept.", { kind: "success" });
    }
    reload();
  }

  subs.push(on("people-changed", () => {
    people = sortPeople(state.people || []);
    render();
  }));

  render();
  reload();
  return {
    unmount() {
      alive = false;
      subs.forEach((off) => off());
    },
  };
}

function initials(name) {
  const words = String(name || "").trim().split(/\s+/).filter((w) => /[A-Za-z0-9]/.test(w));
  if (!words.length) return "?";
  const first = words[0][0];
  const last = words.length > 1 ? words[words.length - 1][0] : "";
  return (first + last).toUpperCase();
}
