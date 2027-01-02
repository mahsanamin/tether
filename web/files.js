// Files in room notes: limits, names, wording and the requests themselves.
// Every request stays on this origin. Only send a configured token in a header.
import { uuid } from "./dom.js?v=104";
import { isUuid } from "./links.js?v=104";

const STALL = 30000;
const RASTER = /^image\/(png|jpeg|webp)$/;
export const isRaster = type => RASTER.test(type);

// What the server accepts, or null when it did not say.
export function limitsOf(value) {
  const keys = ["files", "file_bytes", "post_bytes", "days"];
  if (Number.isInteger(value?.photo_days) && value.photo_days >= 0) keys.push("photo_days");
  return value && keys.every(k => Number.isFinite(value[k]) && (k === "photo_days" || value[k] > 0))
    ? Object.fromEntries(keys.map(k => [k, value[k]])) : null;
}
export function retention(limits) {
  if (!limits) return "";
  const days = n => n + (n === 1 ? " day." : " days.");
  if (limits.photo_days == null) return " Files are deleted after " + days(limits.days);
  return (limits.photo_days ? " Photos expire after " + days(limits.photo_days) : " Photos have no expiry.")
    + " Other files expire after " + days(limits.days);
}
export function sizeText(n) {
  if (!Number.isFinite(n) || n < 0) return "Unknown size";
  if (n < 1024) return n + (n === 1 ? " byte" : " bytes");
  if (n < 1024 * 1000) return Math.max(1, Math.round(n / 1024)) + " KB";
  return String(Math.round(n / 1024 / 102.4) / 10) + " MB";
}
export const limitText = n => n >= 1048576 && n % 1048576 === 0 ? n / 1048576 + " MiB" : sizeText(n);
export const countText = n => n + (n === 1 ? " file" : " files");

// The common blocked types, to name the file at once. The server checks all
// of them, and the contents too.
const BLOCKED = new Set(("app apk bash bat cmd com command cjs dmg docm exe hta htm html jar js mjs msi php pkg pl"
  + " pptm ps1 py rb scpt sh svg svgz vbs xhtml xlsm zsh").split(" "));
export function nameProblem(name) {
  if (!name.trim() || /[/\\:\p{Cc}]/u.test(name)) return "has a character in its name that cannot be stored. Rename it first.";
  return name.normalize("NFKC").split(".").slice(1).some(part => BLOCKED.has(part.trim().toLowerCase()))
    ? "is a script, web page or program. Those are not accepted." : "";
}
// The server stores plain ASCII names, so two names can become the same one.
const stored = name => name.normalize("NFKC").trim().replace(/[. ]+$/, "").replace(/[^A-Za-z0-9._ -]/g, "_").replace(/^[. ]+/, "");
export async function sameFile(a, b) {
  if (a.size !== b.size || stored(a.name) !== stored(b.name)) return false;
  const [x, y] = (await Promise.all([a.arrayBuffer(), b.arrayBuffer()])).map(buffer => new Uint8Array(buffer));
  return x.every((v, i) => v === y[i]);
}

export function address(room, file, preview) {
  if (!isUuid(room) || (file !== undefined && !isUuid(file))) throw Error("Not a room file");
  return "/api/rooms/" + room + "/files" + (file ? "/" + file + (preview ? "/preview" : "") : "");
}
export function parse(text) {
  try {
    const value = JSON.parse(text);
    return value && typeof value === "object" ? value : null;
  } catch { return null; }
}
// Why a request was refused. An answer that is not from Tether, such as a
// proxy page, still gets a sentence that says what to do.
export function refusal(status, body) {
  const code = typeof body?.code === "string" ? body.code : "";
  const said = typeof body?.message === "string" ? body.message.slice(0, 300) : "";
  if ([401, 403].includes(status)) return { code: "unauthorized", text: "Check your sign-in or access token in another tab, then try again here." };
  if (status === 404) return { code: "not_found", text: "Tether could not find this room or file. It may have been deleted." };
  if (status === 410) return { code: "unavailable", text: "This file is not available any more." };
  if (status === 413 && !said) return { code: "limit", text: "This is larger than the server accepts." };
  if (status === 429 && !said) return { code: "busy", text: "The server is busy with other uploads. Try again shortly." };
  return { code, text: said || "Tether refused this request (" + status + ")." };
}
export class Refused extends Error {
  constructor({ code, text }) {
    super(text);
    this.code = code;
  }
}

// The referrer policy stays at its default. With "no-referrer" a browser sends
// "Origin: null" on changes, which the server refuses.
export function fileHeaders(token, write = false) {
  return { ...(token ? { "X-Tether-Token": token } : {}), ...(write ? { "X-Tether-CSRF": "1" } : {}) };
}
function send(url, token, extra) {
  return fetch(url, { mode: "same-origin", credentials: "same-origin", cache: "no-store", redirect: "error", ...extra,
    headers: { ...fileHeaders(token, extra.method === "DELETE" || extra.method === "POST"), ...extra.headers } });
}
// A copy belongs to an existing message. The URL is a form field only.
export async function attachCopy(room, message, source, file, token) {
  if (!isUuid(message)) throw Error("Not a room message");
  const id = uuid(), form = new FormData(), stop = new AbortController();
  form.append("request_id", id);
  form.append("source_url", source);
  form.append("files", file, file.name);
  const timer = setTimeout(() => stop.abort(), 90000);
  try {
    const res = await send(address(room, message) + "/artifacts", token, { method: "POST", body: form, signal: stop.signal });
    const body = parse(await res.text());
    if (res.status === 200 && body?.request_id === id && body.room_id === room && body.message_id === message && isUuid(body.artifact_id)) return;
    if (res.ok || res.status >= 500) throw Error("No clear answer");
    throw new Refused(refusal(res.status, body));
  } catch (e) {
    if (e instanceof Refused) throw e;
    throw new Refused({ code: "unconfirmed", text: "Upload not confirmed. Check the message before trying again." });
  } finally {
    clearTimeout(timer);
  }
}
// The bytes of one stored file. It fails unless all of them arrived.
export async function load(url, token, size, signal) {
  const stop = new AbortController(), end = () => stop.abort();
  signal?.addEventListener("abort", end);
  if (signal?.aborted) end();
  let timer = setTimeout(end, STALL);
  try {
    const res = await send(url, token, { signal: stop.signal });
    if (!res.ok) throw new Refused(refusal(res.status, parse(await res.text())));
    const parts = [], reader = res.body.getReader();
    let got = 0;
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      clearTimeout(timer);
      timer = setTimeout(end, STALL);
      got += value.length;
      if (got > size) break;
      parts.push(value);
    }
    if (got !== size) {
      end();
      throw new Refused({ code: "incomplete", text: "The file did not arrive complete. Try again." });
    }
    return { parts, type: (res.headers.get("Content-Type") || "").split(";")[0].trim().toLowerCase() };
  } catch (e) {
    if (e instanceof Refused) throw e;
    throw new Refused({ code: "lost", text: "Could not get the file from Tether. Check the connection and try again." });
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", end);
  }
}
// Remove one stored file. No clear answer means it may have happened.
export async function erase(room, file, token, request_id) {
  const stop = new AbortController(), timer = setTimeout(() => stop.abort(), 15000);
  try {
    const res = await send(address(room, file), token, { method: "DELETE", signal: stop.signal,
      headers: { "Content-Type": "application/json" }, body: JSON.stringify({ request_id, confirmed: true }) });
    const body = parse(await res.text());
    if (res.status === 200 && body?.request_id === request_id && body.room_id === room && body.file_id === file) return;
    if (res.ok || res.status >= 500) throw Error("No clear answer");
    throw new Refused(refusal(res.status, body));
  } catch (e) {
    if (e instanceof Refused) throw e;
    throw new Refused({ code: "unconfirmed", text: "Not confirmed. The file may already be removed. Retry repeats the same request." });
  } finally {
    clearTimeout(timer);
  }
}
