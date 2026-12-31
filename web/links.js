// A link identifies a place, never an action. Keep the smaller room/message
// grammar used in conversation text and quotes separate from page navigation.

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export const isUuid = text => typeof text === "string" && UUID.test(text);

export const fragment = (room, message) => "#room=" + room + (message ? "&m=" + message : "");

// null when the fragment is not about a room, { bad: true } when it tries to
// be a room link and is not a valid one.
export function parseFragment(hash) {
  if (!/^#room=/i.test(hash)) return null;
  const found = {};
  for (const part of hash.slice(1).split("&")) {
    const at = part.indexOf("="), key = part.slice(0, at).toLowerCase(), value = part.slice(at + 1);
    if (at < 1 || !["room", "m"].includes(key) || key in found || !isUuid(value)) return { bad: true };
    found[key] = value.toLowerCase();
  }
  return { room: found.room, message: found.m || null };
}

// The page address on its own.
function page() {
  const url = new URL(document.baseURI);
  url.username = url.password = url.search = url.hash = "";
  return url;
}
export function roomLink(room, message) {
  const url = page();
  url.hash = fragment(room, message);
  return url.href;
}
// The room a full link points to, only when it is this same Tether page.
export function roomTarget(text) {
  let url;
  try { url = new URL(text, page()); } catch { return null; }
  const here = page();
  if (url.origin !== here.origin || url.pathname !== here.pathname || url.search || url.username || url.password) return null;
  const target = parseFragment(url.hash);
  return target && !target.bad ? target : null;
}

// Copy text. Private HTTP pages may have no clipboard, so fall back to the
// older command. False means the person has to copy it by hand.
export async function copyText(text, canFallback = () => true, host = document.body) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {}
  if (!canFallback()) return false;
  const box = document.createElement("textarea"), focus = document.activeElement;
  const chosen = getSelection(), range = chosen?.rangeCount ? chosen.getRangeAt(0).cloneRange() : null;
  // A text box changes line breaks, so hand over the text itself.
  const exact = e => {
    e.preventDefault();
    e.clipboardData.setData("text/plain", text);
  };
  box.value = text;
  box.readOnly = true;
  box.style.cssText = "position:fixed;top:0;opacity:0";
  host.append(box); // an open modal makes the rest of the page inert
  box.select();
  let done = false;
  document.addEventListener("copy", exact);
  try { done = document.execCommand("copy"); } catch {}
  document.removeEventListener("copy", exact);
  box.remove();
  focus?.focus?.({ preventScroll: true });
  if (range) { // after the focus, which clears it in WebKit
    chosen.removeAllRanges();
    chosen.addRange(range);
  }
  return done;
}

// Some lists only have names. Keep them out of history, even on private
// HTTP origins without crypto.subtle. These are lookup keys, never grants.
// Match one current row only. Never use a key as an attachment parameter.
export function itemKey(...parts) {
  const text = JSON.stringify(parts);
  return [0x811c9dc5, 0x9e3779b9, 0x85ebca6b, 0xc2b2ae35].map(seed => {
    let n = seed;
    for (let i = 0; i < text.length; i++) n = Math.imul(n ^ text.charCodeAt(i), 16777619);
    return (n >>> 0).toString(16).padStart(8, "0");
  }).join("");
}

const key = value => /^[a-f0-9]{32}$/.test(value);
const filter = value => ["open", "closed", "archived"].includes(value);
const fields = {
  rooms: { filter },
  room: { m: isUuid, agent: isUuid, tab: key, progress: key, question: isUuid, member: isUuid,
    request: isUuid, panel: v => ["details", "results", "links", "agents", "terminals"].includes(v), filter },
  terminals: { session: key, filter: v => v === "starred" },
  machines: { machine: key },
  input: { question: isUuid, prompt: key, agent: isUuid },
  chats: { session: isUuid },
};

export function parseRoute(hash) {
  if (!hash) return null;
  const [head, ...rest] = hash.slice(1).toLowerCase().split("&");
  const section = head.split("=")[0], view = section === "room" ? "rooms" : section;
  if (!Object.hasOwn(fields, section)) return { view: "rooms", bad: true };
  const bad = { view, bad: true }, target = { view };
  if (section === "room") {
    if (!isUuid(head.slice(5))) return bad;
    target.room = head.slice(5);
  } else if (section !== head) return bad;
  for (const part of rest) {
    const [name, value, extra] = part.split("="), field = name === "m" ? "message" : name;
    if (!value || extra !== undefined || !Object.hasOwn(fields[section], name)
      || field in target || !fields[section][name](value)) return bad;
    target[field] = value;
  }
  // A room can also remember its list filter. Only an agent can qualify a
  // tab or progress display. Everything else identifies one item at most.
  const secondary = Number(!!target.tab || !!target.progress);
  if (secondary && !target.agent) return bad;
  if (rest.length > 1 + secondary + Number(!!target.room && !!target.filter)) return bad;
  return target;
}

export function routeHash(target) {
  const { room, view = "rooms" } = target;
  const section = room ? "room" : view;
  if (target.bad || !Object.hasOwn(fields, section) || (room && !isUuid(room))) return "";
  let hash = room ? fragment(room) : "#" + view;
  for (const [name, valid] of Object.entries(fields[section])) {
    const value = target[name === "m" ? "message" : name];
    if (value == null) continue;
    if (typeof value !== "string" || !valid(value)) return "";
    hash += "&" + name + "=" + value;
  }
  return parseRoute(hash).bad ? "" : hash;
}

export function pageLink(target) {
  const hash = routeHash(target);
  if (!hash) return "";
  const url = page();
  url.hash = hash;
  return url.href;
}

// Only handle ordinary activation here. Modified clicks, a long press, and
// the browser's copy/open menu all use the same clean address.
export function linkTo(a, target, click) {
  const href = pageLink(target);
  if (href) a.href = href;
  else a.removeAttribute("href");
  if (!click) return a;
  a.onclick = e => {
    if (e.button || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return;
    e.preventDefault();
    click();
  };
  return a;
}

export function itemLink(target, label, click) {
  const a = linkTo(document.createElement("a"), target, click);
  a.className = "item-link";
  a.title = a.ariaLabel = "Link to " + label;
  a.textContent = "Link";
  return a;
}

// History belongs to the whole app. A local choice records just the final
// destination. Traversal and later snapshots display it without pushing.
export function createAddress(visit, waiting) {
  let current, pending, handled;
  function write(hash, replace) {
    const url = page();
    url.hash = hash;
    if (location.href === url.href) return;
    try { history[replace ? "replaceState" : "pushState"](null, "", url.href); } catch {}
  }
  function record(target, replace = false) {
    pending = null;
    current = { view: "rooms", ...target };
    const hash = routeHash(current);
    if (hash && hash !== location.hash.toLowerCase()) write(hash, replace);
  }
  function follow() {
    if (!pending) return;
    if (document.querySelector("dialog[open]")) return waiting();
    current = pending;
    pending = null;
    visit(current);
  }
  function read() {
    const target = parseRoute(location.hash);
    // Never copy unrecognised parameters into history or a generated link.
    if (target?.bad || location.search) write(target?.bad ? "#" + target.view : location.hash, true);
    handled = location.href;
    if (!target && !current) return visit(null);
    pending = target || { view: "rooms" };
    follow();
  }
  addEventListener("popstate", read);
  addEventListener("hashchange", () => {
    if (handled !== location.href) read();
    handled = undefined;
  });
  document.addEventListener("close", () => queueMicrotask(follow), true);
  return {
    start: read,
    get current() { return current; },
    get waiting() { return !!pending; },
    push: record,
    replace: target => record(target, true),
    go(target) { record(target); visit(current); },
  };
}
