// look.js: the cached look, on the page before the window's first paint.
//
// A plain script that index.html runs in <head>, ahead of the style sheets. main.js cannot do this: it is a module, so
// it and everything it imports run after the page is parsed, and by then the window has painted once (measured in the
// test harness: the first paint about 40 ms before main.js), which showed Classic for a moment at every start.
// Only for a window whose last look was not Classic (main.js keeps the name in localStorage, applyLook): with no look
// cached this does nothing, and Classic starts exactly as it did. A look's colors are set per theme, so the theme
// goes on with it: the cached one, else the system's. main.js then checks the name (a look it does not know comes
// off again) and, once the bootstrap answers, follows the setting.
(() => {
  try {
    const look = localStorage.getItem("daybook.look");
    if (!look || !/^[a-z]+$/.test(look)) return;
    const cached = localStorage.getItem("daybook.theme");
    const dark = cached === "dark" || (cached !== "light" && window.matchMedia("(prefers-color-scheme: dark)").matches);
    const root = document.documentElement;
    root.dataset.theme = dark ? "dark" : "light";
    root.style.colorScheme = root.dataset.theme;
    root.dataset.look = look;
  } catch {
    // storage may be unavailable: main.js applies the look once the bootstrap answers
  }
})();
