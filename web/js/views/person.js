// views/person.js: one person's page (#/person/<id>), SPEC 10.
//
// Contact details with copy buttons, Edit (PATCH sends only the fields that changed, since
// every patched field is locked against seed refreshes), an Active switch, open tasks waiting
// on them (age, category, due), closed history (collapsed), and notes that mention them.

import { h, debounce } from "../util.js";
import { iconButton, catChip, emptyState, toast } from "../ui.js";
import { on, emit, catById, refreshPeople } from "../state.js";
import { get, patch } from "../api.js";
import {
  badge, button, sectionHead, switchControl, taskList, outline, dayGroup, copyWithToast, errorLine, loadFailure, keepFocus,
} from "./record.js";
import { personForm, nameProblem, sideLabel } from "./people.js";

// Where a person came from (people.SOURCES)
const SOURCES = {
  core_md: "People file",
  matrix_contacts: "Contract matrix contacts",
  manual: "Added in the app",
  inline: "Added from a note",
};

const FIELD_NAMES = { name: "name", role: "role", org: "org", side: "side", email: "email", vendor_category_id: "linked vendor", notes: "notes", active: "active" };

function same(a, b) {
  const norm = (v) => (v == null || v === "" ? null : typeof v === "string" ? v.trim() : v);
  return norm(a) === norm(b);
}

export async function mount(el, params) {
  const id = Number(params.id);
  const page = h("div", { class: "page per" });
  el.append(page);
  const back = { href: "#/people", label: "Go to People" };
  if (!Number.isInteger(id)) {
    page.append(loadFailure({ status: 404 }, "person", back));
    return {};
  }

  let data = null;
  let alive = true;
  let editing = false;
  let closedOpen = false;
  const subs = [];
  const head = h("div", { class: "per-head" });
  const card = h("div", { class: "per-card-slot" });
  const body = h("div", { class: "per-body" });
  page.append(head, card, body);

  async function load() {
    let next;
    try {
      next = await get(`/api/people/${id}/page`);
    } catch (err) {
      if (!alive) return;
      if (!data) page.replaceChildren(loadFailure(err, "person", back));
      return;
    }
    if (!alive) return;
    data = next;
    render();
  }

  function person() {
    return data.person;
  }

  function render() {
    keepFocus(page, () => {
      drawHead();
      if (!editing) drawCard();
      drawBody();
    });
  }

  function drawHead() {
    const p = person();
    const sub = [p.role, p.org].filter(Boolean).join(", ");
    const active = switchControl("Active", p.active !== false, (on) => setActive(on), {
      fk: "active",
      title: "Inactive people sort last and keep their history",
    });
    const edit = button("Edit", () => startEdit(), { icon: "pencil", fk: "edit", disabled: editing });
    head.replaceChildren(h(
      "header",
      { class: "page-header per-header" },
      h(
        "div",
        { class: "pg-titles" },
        h("h1", { class: "page-title" }, h("span", { text: p.name }), p.active === false ? badge("Inactive", "warn") : null),
        h("div", { class: "page-subtitle" }, sub || (p.side ? sideLabel(p.side) : "No role yet")),
      ),
      h("div", { class: "pg-header-actions" }, active, edit),
    ));
  }

  function drawCard() {
    const p = person();
    const vendor = data.vendor || (p.vendor_category_id != null ? catById(p.vendor_category_id) : null);
    const rows = [];
    const row = (label, value, extra) => rows.push(h("div", { class: "per-row" }, h("dt", { text: label }), h("dd", {}, value, extra || null)));
    row("Name", h("span", { text: p.name }), iconButton("copy", `Copy name: ${p.name}`, () => copyWithToast(p.name, "Name copied."), { small: true }));
    if (p.email) {
      row("Email", h("span", { class: "per-email", text: p.email }), iconButton("copy", `Copy email: ${p.email}`, () => copyWithToast(p.email, "Email copied."), { small: true }));
    } else {
      row("Email", h("span", { class: "muted", text: "None" }));
    }
    row("Role", h("span", { class: p.role ? null : "muted", text: p.role || "None" }));
    row("Org", h("span", { class: p.org ? null : "muted", text: p.org || "None" }));
    row("Side", h("span", { class: p.side ? null : "muted", text: p.side ? sideLabel(p.side) : "Not set" }));
    row("Linked vendor", vendor ? catChip(vendor, { href: `#/category/${vendor.id}` }) : h("span", { class: "muted", text: "None" }));
    if (p.notes) row("Notes", h("span", { class: "per-notes", text: p.notes }));
    const source = SOURCES[p.source] || p.source || "Unknown";
    const locked = (p.locked_fields || []).map((k) => FIELD_NAMES[k] || k);
    row("Source", h("span", { class: "muted", text: locked.length ? `${source}. Edited here: ${locked.join(", ")} (kept on refresh).` : source }));
    const copyAll = p.email ? button("Copy name and email", () => copyWithToast(`${p.name} <${p.email}>`, "Name and email copied."), { ghost: true, icon: "copy" }) : null;
    card.replaceChildren(h(
      "section",
      { class: "per-card", "aria-label": "Contact details" },
      h("dl", { class: "per-details" }, rows),
      copyAll ? h("div", { class: "per-card-foot" }, copyAll) : null,
    ));
  }

  function startEdit() {
    if (editing) return;
    editing = true;
    const p = person();
    const form = personForm(p, "edit");
    const err = errorLine();
    const save = h("button", { type: "submit", class: "btn primary", text: "Save" });
    const cancel = h("button", { type: "button", class: "btn ghost", text: "Cancel", onClick: stopEdit });
    const wrap = h(
      "form",
      { class: "per-card per-edit pg-form", "aria-label": `Edit ${p.name}`, novalidate: true },
      form.el,
      err.el,
      h("div", { class: "pg-form-actions" }, cancel, save),
    );
    wrap.addEventListener("submit", async (e) => {
      e.preventDefault();
      const v = form.values();
      const problem = nameProblem(v.name);
      if (problem) {
        err.show(problem);
        return;
      }
      const changes = {};
      for (const [k, val] of Object.entries(v)) if (!same(val, p[k])) changes[k] = val;
      if (!Object.keys(changes).length) {
        stopEdit();
        return;
      }
      save.disabled = true;
      let updated;
      try {
        updated = await patch(`/api/people/${id}`, changes, { quiet: true });
      } catch (ex) {
        save.disabled = false;
        err.show(ex.status === 409 ? `${v.name} is already in People.` : ex.message || "The changes could not be saved.");
        return;
      }
      data.person = updated;
      editing = false;
      refreshPeople().catch(() => {});
      if ("name" in changes) emit("tasks-changed");
      toast("Saved.", { kind: "success" });
      render();
      const editBtn = head.querySelector('[data-fk="edit"]');
      if (editBtn) editBtn.focus();
      reload();
    });
    wrap.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !e.defaultPrevented) {
        e.preventDefault();
        stopEdit();
      }
    });
    card.replaceChildren(wrap);
    drawHead();
    form.focus();
  }

  function stopEdit() {
    editing = false;
    render();
    const edit = head.querySelector('[data-fk="edit"]');
    if (edit) edit.focus();
  }

  async function setActive(active) {
    let updated;
    try {
      updated = await patch(`/api/people/${id}`, { active });
    } catch {
      return false;
    }
    data.person = updated;
    refreshPeople().catch(() => {});
    render();
    toast(active ? `${updated.name} is active.` : `${updated.name} is inactive and sorts last.`);
    return true;
  }

  function drawBody() {
    const p = person();
    const first = p.name.split(/\s+/)[0] || p.name;
    const open = data.open_tasks || [];
    const closed = data.closed_tasks || [];
    const mentions = data.mentions || [];
    const byDay = [];
    for (const m of mentions) {
      const last = byDay[byDay.length - 1];
      if (last && last.day === m.day) last.entries.push({ block: m.block, children: [] });
      else byDay.push({ day: m.day, entries: [{ block: m.block, children: [] }] });
    }
    const det = h(
      "details",
      { class: "section per-section per-closed", open: closedOpen && closed.length > 0 },
      h("summary", { class: "pg-summary" }, h("span", { class: "section-title" }, "Closed", h("span", { class: "badge pg-count", text: String(closed.length) }))),
      closed.length ? taskList(closed, { hideWait: true }) : emptyState("Nothing closed yet."),
    );
    det.addEventListener("toggle", () => {
      closedOpen = det.open;
    });
    body.replaceChildren(
      h(
        "section",
        { class: "section per-section", "aria-label": `Waiting on ${p.name}` },
        sectionHead(`Waiting on ${first}`, open.length),
        open.length ? taskList(open, { hideWait: true }) : emptyState(`Nothing is waiting on ${p.name}. Add wait:[${p.name}] to a task.`),
      ),
      det,
      h(
        "section",
        { class: "section per-section", "aria-label": "Mentions" },
        sectionHead("Mentions", mentions.length),
        mentions.length ? h("div", { class: "per-mentions" }, byDay.map((d) => dayGroup(d.day, outline(d.entries, { jump: true }))))
          : emptyState(`No notes mention ${p.name} yet.`),
        mentions.length >= 200 ? h("p", { class: "meta", text: "Showing the newest 200 mentions." }) : null,
      ),
    );
  }

  const reload = debounce(() => load(), 60);
  subs.push(on("tasks-changed", () => reload()));
  subs.push(on("categories-changed", () => {
    if (data && !editing) render();
  }));

  await load();
  return {
    unmount() {
      alive = false;
      reload.cancel();
      subs.forEach((off) => off());
    },
  };
}

