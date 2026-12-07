// api.js: JSON calls to the local SAM Daybook server.
//
// Paths start with "/api/" ("days/2026-11-03" is shorthand for "/api/days/2026-11-03").
// Every request carries X-Daybook: 1 and X-Daybook-Client: <clientId> (the server requires
// them on writes). A failed write shows a toast and throws ApiError; a failed GET only throws.
// Pass {quiet: true} as the last argument to handle a write error yourself (no toast).
//
// After bootstrap every request also names the install id of the database this window was
// opened for (X-Daybook-Install). Edge keeps windows per port, and another copy of the app can
// take this port once this window's own server stopped: that copy refuses the request with 421,
// so nothing of this window (a save, a crash journal replay, Quit) reaches its database. Then
// every call stays pending, as after Quit, and onOtherCopy's handler shows the server's sentence.
//
// connection.up says whether the server answers. A request that gets no answer at all sets it false;
// then a quiet GET /api/ping every 2 s looks for the server, and the first answer to any request sets
// it true again. Each change goes to onConnection's handler (nav.js turns them into the events
// "connection-lost" and "connection-restored").

import { uuid } from "./util.js";
import { toast } from "./ui.js";

const CLIENT_KEY = "daybook.clientId";

function initClientId() {
  try {
    let id = sessionStorage.getItem(CLIENT_KEY);
    if (!id) {
      id = uuid();
      sessionStorage.setItem(CLIENT_KEY, id);
    }
    return id;
  } catch {
    return uuid();
  }
}

/** One id per window (kept in sessionStorage so a reload keeps it). */
export const clientId = initClientId();

export class ApiError extends Error {
  constructor(message, status = 0, data = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.data = data;
  }
}

let stopped = false;
let installId = null;       // the database this window was opened for (bootstrap install_id)
let otherCopyHandler = null;
let connectionHandler = null;
let pingTimer = null;
const PING_MS = 2000;       // while the server does not answer, how often a quiet ping looks for it

/** The answer of a server for another copy of the app (app.OTHER_COPY_STATUS). */
export const OTHER_COPY_STATUS = 421;

// A request with no answer: a write says it did not save, a read only that the app is not running.
const NOT_RUNNING = "SAM Daybook is not running. Start it, then try again.";
const NOT_SAVED = "SAM Daybook is not running, so this did not save. Start it, then try again.";

/** Whether this window's server answers: false after a request got no answer, until a request gets one again. */
export const connection = { up: true };

/** After Quit: every later call stays pending forever (no errors, no requests). */
export function stopRequests() {
  stopped = true;
  clearTimeout(pingTimer);
  pingTimer = null;
}

/** fn(up) runs each time connection.up changes. */
export function onConnection(fn) {
  connectionHandler = fn;
}

function setConnection(up) {
  if (stopped || connection.up === up) return;
  connection.up = up;
  clearTimeout(pingTimer);
  pingTimer = up ? null : setTimeout(ping, PING_MS);
  if (connectionHandler) connectionHandler(up);
}

/** One quiet GET /api/ping while the server does not answer; any answer ends the loop (request() sets it up). */
async function ping() {
  pingTimer = null;
  if (stopped || connection.up) return;
  try {
    await request("GET", "/api/ping");
  } catch {
    // no answer yet; an error answer still counts as an answer
  }
  if (!stopped && !connection.up && !pingTimer) pingTimer = setTimeout(ping, PING_MS);
}

/** Name this window's database (bootstrap install_id) in every later request. */
export function setInstallId(id) {
  installId = id ? String(id) : null;
}

/** fn(message) runs once when a server for another copy of the app refuses this window. */
export function onOtherCopy(fn) {
  otherCopyHandler = fn;
}

function otherCopy(data) {
  if (stopped) return;
  stopped = true;
  const message = (data && typeof data === "object" && data.error) || "";
  if (otherCopyHandler) otherCopyHandler(message);
}

function headers(hasBody) {
  const out = { Accept: "application/json", "X-Daybook": "1", "X-Daybook-Client": clientId };
  if (installId) out["X-Daybook-Install"] = installId;
  if (hasBody) out["Content-Type"] = "application/json";
  return out;
}

/** Build "/api/..." plus a query string. null, undefined, and "" values are left out; booleans become 1 or 0. */
export function apiUrl(path, params) {
  let url = String(path);
  if (!url.startsWith("/")) url = `/api/${url}`;
  if (params) {
    const qs = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value == null || value === "") continue;
      const values = Array.isArray(value) ? value : [value];
      for (const v of values) {
        if (v == null || v === "") continue;
        qs.append(key, typeof v === "boolean" ? (v ? "1" : "0") : String(v));
      }
    }
    const s = qs.toString();
    if (s) url += (url.includes("?") ? "&" : "?") + s;
  }
  return url;
}

async function readBody(res) {
  if (res.status === 204) return null;
  const type = res.headers.get("content-type") || "";
  try {
    if (type.includes("application/json")) return await res.json();
    const text = await res.text();
    return text === "" ? null : text;
  } catch {
    return null;
  }
}

/** Generic request; method GET, POST, PATCH, PUT, or DELETE. opts {params, body, quiet, signal}. */
export async function request(method, path, opts = {}) {
  if (stopped) return new Promise(() => {});
  const { params, body, quiet = false, signal } = opts;
  const write = method !== "GET" && method !== "HEAD";
  const init = {
    method,
    headers: headers(body !== undefined),
    credentials: "same-origin",
    cache: "no-store",
    signal,
  };
  if (body !== undefined) init.body = JSON.stringify(body);
  let res;
  try {
    res = await fetch(apiUrl(path, params), init);
  } catch (err) {
    if (err && err.name === "AbortError") throw err;
    if (stopped) return new Promise(() => {});
    setConnection(false);
    const e = new ApiError(write ? NOT_SAVED : NOT_RUNNING, 0, null);
    if (write && !quiet) toast(e.message, { kind: "error" });
    throw e;
  }
  const data = await readBody(res);
  if (res.status === OTHER_COPY_STATUS) {
    otherCopy(data);        // this window's own server is gone: never retry into another copy's database
    return new Promise(() => {});
  }
  setConnection(true);      // the server answered (an error answer too)
  if (!res.ok) {
    const message = (data && typeof data === "object" && data.error) || `SAM Daybook could not do that (error ${res.status}). Try again.`;
    const e = new ApiError(message, res.status, data);
    if (write && !quiet) toast(message, { kind: "error" });
    throw e;
  }
  return data;
}

export function get(path, params, opts = {}) {
  return request("GET", path, { ...opts, params });
}

export function post(path, body = {}, opts = {}) {
  return request("POST", path, { ...opts, body });
}

export function patch(path, body = {}, opts = {}) {
  return request("PATCH", path, { ...opts, body });
}

/** Fire-and-forget POST that survives page unload (pagehide flush). Returns the fetch promise. */
export function postKeepalive(path, body = {}) {
  if (stopped) return Promise.resolve(null);
  const promise = fetch(apiUrl(path), {
    method: "POST",
    keepalive: true,
    headers: headers(true),
    credentials: "same-origin",
    body: JSON.stringify(body),
  });
  promise.catch(() => {});
  return promise;
}
