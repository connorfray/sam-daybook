// views/firstrun.js: the first-run card on Today, for a new database (no name set yet).
//
// firstRunCard({ suggestedMirror, onDone }) returns the card. It asks for
// the user's name, which goes in the files the app writes, and, when the server suggests one (bootstrap "setup":
// Documents\SAM Daybook while no folder is set), offers that folder as the folder Claude reads, ticked. Start, or
// Enter in the name field, saves both in one PATCH /api/settings through state.saveSettings, so state.settings,
// state.setup and state.sources follow, then calls onDone(answer). With no name it asks for one and sends nothing.
// A refused save keeps the card as it is, and api.js shows the server's sentence.

import { h } from "../util.js";
import { saveSettings } from "../state.js";

/** help_text.WITHOUT_CLAUDE: SAM Daybook needs no Claude, and Claude only reads copies. */
export const WITHOUT_CLAUDE = "SAM Daybook works fully without Claude. To let Claude read your notes, set the folder "
  + "Claude reads in Settings, Paths, and add that folder in Claude. Claude reads copies there and cannot change your "
  + "notes.";

const NAME_MAX = 120;     // app.clean_setting: a name is 1 to 120 characters

export function firstRunCard({ suggestedMirror = "", onDone = () => {} } = {}) {
  const folder = String(suggestedMirror || "");
  const error = h("p", { class: "pg-error firstrun-error", id: "firstrun-error", role: "alert", hidden: true });
  const name = h("input", {
    id: "firstrun-name",
    class: "input firstrun-name",
    type: "text",
    autocomplete: "name",
    maxlength: String(NAME_MAX),
    spellcheck: "false",
    "aria-describedby": "firstrun-name-help",
  });
  const tick = folder ? h("input", {
    id: "firstrun-folder",
    type: "checkbox",
    checked: true,
    "aria-describedby": "firstrun-folder-path firstrun-folder-help",
  }) : null;
  const start = h("button", { type: "button", class: "btn primary firstrun-start", text: "Start", onClick: () => submit() });
  let busy = false;

  function showError(text) {
    error.textContent = text;
    error.hidden = !text;
    if (text) name.setAttribute("aria-invalid", "true");
    else name.removeAttribute("aria-invalid");
    name.setAttribute("aria-describedby", text ? "firstrun-name-help firstrun-error" : "firstrun-name-help");
  }

  async function submit() {
    if (busy) return;
    const value = name.value.trim();
    if (!value) {
      showError("Type your name.");
      name.focus();
      return;
    }
    showError("");
    const body = { user_name: value };
    if (tick && tick.checked) body.mirror_root = folder;
    busy = true;
    start.setAttribute("aria-disabled", "true");
    let saved = null;
    try {
      saved = await saveSettings(body);     // never throws; null when refused (api.js said why)
    } finally {
      busy = false;
      start.removeAttribute("aria-disabled");
    }
    if (saved) onDone(saved);
  }

  name.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.isComposing) return;
    e.preventDefault();
    submit();
  });
  name.addEventListener("input", () => {
    if (!error.hidden && name.value.trim()) showError("");
  });

  return h(
    "section",
    { class: "firstrun", "aria-labelledby": "firstrun-title" },
    h("h2", { class: "firstrun-title", id: "firstrun-title", text: "Set up SAM Daybook" }),
    h(
      "div",
      { class: "firstrun-field" },
      h("label", { class: "firstrun-label", htmlFor: "firstrun-name", text: "Your name" }),
      h("p", { class: "firstrun-help", id: "firstrun-name-help", text: "For the files the app writes." }),
      name,
      error,
    ),
    tick ? h(
      "div",
      { class: "firstrun-folder" },
      h("label", { class: "firstrun-check" }, tick, h("span", { text: "Folder Claude reads" })),
      h("p", { class: "mono firstrun-path", id: "firstrun-folder-path", text: folder }),
      h("p", {
        class: "firstrun-help",
        id: "firstrun-folder-help",
        text: "Plain-text copies of your notes for your Claude to read. Untick to skip; you can set it later.",
      }),
    ) : null,
    h("p", { class: "firstrun-note", text: "Renewal dates and vendor folders are optional. Set them up later in Settings." }),
    h("p", { class: "firstrun-note", text: WITHOUT_CLAUDE }),
    h("div", { class: "firstrun-actions" }, start),
  );
}
