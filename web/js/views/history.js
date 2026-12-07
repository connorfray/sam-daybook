// views/history.js: History (#/history, #/history?month=2026-10), SPEC 7.4.
//
// A month calendar with activity dots (previous and next month, arrow keys move between days)
// and the month's days with content, newest first: first line and counts (notes, tasks opened,
// tasks closed). Selecting a day opens the Day view and sets the radar as of that day
// (state.radarAsOf plus the radar-asof event).

import { h, fmt, plural, addDays, parseIso, toIso } from "../util.js";
import { iconButton, emptyState, loadFailed } from "../ui.js";
import { state, on, setRadarAsOf } from "../state.js";
import { get } from "../api.js";
import { navigate } from "../router.js";
import { todayIso, pageHeader, button } from "./record.js";

const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
  "October", "November", "December"];
const WEEKDAYS = [["Su", "Sunday"], ["Mo", "Monday"], ["Tu", "Tuesday"], ["We", "Wednesday"], ["Th", "Thursday"],
  ["Fr", "Friday"], ["Sa", "Saturday"]];

function monthLabel(month) {
  const [y, m] = month.split("-").map(Number);
  return `${MONTHS[m - 1]} ${y}`;
}

function shiftMonth(month, n) {
  const [y, m] = month.split("-").map(Number);
  const d = new Date(y, m - 1 + n, 1);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
}

function level(notes) {
  if (!notes) return 0;
  if (notes <= 3) return 1;
  if (notes <= 8) return 2;
  return 3;
}

/** Open a day; past days set the radar as of that day (re-asserted once the day view shows it). */
export function openDay(date) {
  const asOf = date < todayIso() ? date : null;
  setRadarAsOf(asOf);
  if (asOf) {
    let timer = null;
    const off = on("day-shown", (d) => {
      if (!d || d.date !== date) return;
      off();
      clearTimeout(timer);
      if (state.radarAsOf !== asOf) setRadarAsOf(asOf);
    });
    timer = setTimeout(off, 5000);
  }
  navigate(`#/day/${date}`);
}

export async function mount(el, params, query) {
  let today = todayIso();
  let month = /^\d{4}-(0[1-9]|1[0-2])$/.test(query.month || "") ? query.month : today.slice(0, 7);
  let focusIso = null;
  let alive = true;
  let seq = 0;
  const cache = new Map();
  const subs = [];

  const title = h("h2", { class: "hist-month", "aria-live": "polite" });
  const grid = h("div", { class: "hist-grid", role: "grid", "aria-labelledby": "hist-month-title" });
  title.id = "hist-month-title";
  const listEl = h("div", { class: "hist-list" });
  const summary = h("span");

  const prev = iconButton("chevron-left", "Previous month", () => show(shiftMonth(month, -1)));
  const next = iconButton("chevron-right", "Next month", () => show(shiftMonth(month, 1)));
  const thisMonth = button("This month", () => show(today.slice(0, 7), today), { ghost: true });

  const page = h(
    "div",
    { class: "page wide hist" },
    pageHeader("History", summary),
    h(
      "div",
      { class: "hist-layout" },
      h(
        "section",
        { class: "hist-cal", "aria-label": "Calendar" },
        h("div", { class: "hist-cal-head" }, title, h("span", { class: "spacer" }), prev, next),
        grid,
        h("div", { class: "hist-cal-foot" }, thisMonth, h("span", { class: "hist-legend meta" },
          h("span", { class: "hist-dot lv2", "aria-hidden": "true" }), "Days with notes")),
      ),
      h("section", { class: "hist-days", "aria-label": "Days with notes" }, listEl),
    ),
  );
  el.append(page);

  grid.addEventListener("focusin", (e) => {
    const date = e.target && e.target.dataset ? e.target.dataset.date : null;
    if (date && date !== focusIso) moveFocus(date, false);
  });

  grid.addEventListener("keydown", (e) => {
    if (e.altKey || e.ctrlKey || e.metaKey) return;   // the app's keys (Alt+Left and Alt+Right change the day)
    const steps = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 };
    let target = null;
    if (e.key in steps) target = addDays(focusIso, steps[e.key]);
    else if (e.key === "PageUp" || e.key === "PageDown") {
      const d = parseIso(focusIso);
      const n = e.key === "PageUp" ? -1 : 1;
      const to = new Date(d.getFullYear(), d.getMonth() + n, 1);
      const last = new Date(to.getFullYear(), to.getMonth() + 1, 0).getDate();
      to.setDate(Math.min(d.getDate(), last));
      target = toIso(to);
    } else if (e.key === "Home") target = addDays(focusIso, -parseIso(focusIso).getDay());
    else if (e.key === "End") target = addDays(focusIso, 6 - parseIso(focusIso).getDay());
    if (!target) return;
    e.preventDefault();
    if (target.slice(0, 7) !== month) show(target.slice(0, 7), target, true);
    else moveFocus(target, true);
  });

  function moveFocus(iso, focus) {
    focusIso = iso;
    for (const cell of grid.querySelectorAll(".hist-cell[data-date]")) {
      cell.tabIndex = cell.dataset.date === iso ? 0 : -1;
    }
    const cell = grid.querySelector(`.hist-cell[data-date="${iso}"]`);
    if (focus && cell) cell.focus();
  }

  async function show(m, focusDate, focus) {
    month = m;
    const mine = ++seq;
    const hash = m === today.slice(0, 7) ? "#/history" : `#/history?month=${m}`;
    if (location.hash !== hash) history.replaceState(null, "", hash);
    title.textContent = monthLabel(m);
    let data = cache.get(m);
    if (!data) {
      try {
        data = await get("/api/history", { month: m });
        cache.set(m, data);
      } catch (err) {
        if (!alive || mine !== seq) return;
        renderCalendar({ days: [] }, focusDate, focus);
        listEl.replaceChildren(loadFailed("This month", err, () => show(m, focusDate, false)));
        return;
      }
    }
    if (!alive || mine !== seq) return;
    renderCalendar(data, focusDate, focus);
    renderList(data);
  }

  function renderCalendar(data, focusDate, focus) {
    const byDate = new Map((data.days || []).map((d) => [d.date, d]));
    const [y, m] = month.split("-").map(Number);
    const first = new Date(y, m - 1, 1);
    const daysIn = new Date(y, m, 0).getDate();
    const wanted = focusDate && focusDate.slice(0, 7) === month ? focusDate
      : today.slice(0, 7) === month ? today
        : (data.days || []).length ? data.days[data.days.length - 1].date : `${month}-01`;
    focusIso = wanted;
    grid.replaceChildren(h("div", { class: "hist-row hist-weekdays", role: "row" },
      WEEKDAYS.map(([abbr, full]) => h("span", { class: "hist-wd", role: "columnheader", title: full, "aria-label": full, text: abbr }))));
    let row = h("div", { class: "hist-row", role: "row" });
    for (let i = 0; i < first.getDay(); i += 1) row.append(h("span", { class: "hist-cell is-blank", role: "gridcell", "aria-hidden": "true" }));
    for (let day = 1; day <= daysIn; day += 1) {
      const iso = `${month}-${String(day).padStart(2, "0")}`;
      const info = byDate.get(iso);
      const notes = info ? info.notes : 0;
      const lv = level(notes);
      const label = info
        ? `${fmt.weekdayDate(iso)}, ${plural(notes, "note")}, ${info.opened} opened, ${info.closed} closed`
        : `${fmt.weekdayDate(iso)}, no notes`;
      row.append(h(
        "button",
        {
          type: "button",
          role: "gridcell",
          class: ["hist-cell", lv && "has-notes", iso === today && "is-today", iso > today && "is-future"],
          tabindex: iso === wanted ? "0" : "-1",
          "aria-label": label,
          "aria-current": iso === today ? "date" : null,
          title: info && info.first_line ? info.first_line : null,
          dataset: { date: iso },
          onClick: () => openDay(iso),
        },
        h("span", { class: "hist-num", text: String(day) }),
        h("span", { class: ["hist-dot", lv && `lv${lv}`], "aria-hidden": "true" }),
      ));
      if (row.children.length === 7) {
        grid.append(row);
        row = h("div", { class: "hist-row", role: "row" });
      }
    }
    if (row.children.length) {
      while (row.children.length < 7) row.append(h("span", { class: "hist-cell is-blank", role: "gridcell", "aria-hidden": "true" }));
      grid.append(row);
    }
    if (focus) moveFocus(wanted, true);
  }

  function renderList(data) {
    const days = (data.days || []).slice().sort((a, b) => (a.date < b.date ? 1 : -1));
    const notes = days.reduce((n, d) => n + (d.notes || 0), 0);
    summary.textContent = days.length
      ? `${monthLabel(month)}: ${plural(days.length, "day")} with notes, ${plural(notes, "note")}`
      : monthLabel(month);
    if (!days.length) {
      listEl.replaceChildren(emptyState(`No notes in ${monthLabel(month)}.`));
      return;
    }
    listEl.replaceChildren(h("ul", { class: "list hist-rows" }, days.map((d) => h(
      "li",
      {},
      h(
        "a",
        {
          class: ["list-row", "hist-row-link", d.date === today && "is-today"],
          href: `#/day/${d.date}`,
          dataset: { date: d.date },
          onClick: (e) => {
            e.preventDefault();
            openDay(d.date);
          },
        },
        h("span", { class: "hist-row-date" }, h("span", { text: fmt.weekdayDate(d.date) }), d.date === today ? h("span", { class: "badge accent", text: "Today" }) : null),
        h("span", { class: ["hist-row-first", !d.first_line && "muted"], text: d.first_line || "Empty lines only" }),
        h("span", { class: "hist-row-counts meta" },
          h("span", { text: plural(d.notes || 0, "note") }),
          h("span", { class: !d.opened ? "is-zero" : null, text: `${d.opened || 0} opened` }),
          h("span", { class: !d.closed ? "is-zero" : null, text: `${d.closed || 0} closed` })),
      ),
    ))));
  }

  subs.push(on("today-changed", () => {
    today = todayIso();
    cache.clear();
    show(month, focusIso);
  }));

  await show(month);
  return {
    unmount() {
      alive = false;
      subs.forEach((off) => off());
    },
  };
}
