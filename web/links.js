// Private room links: #room=<id> or #room=<id>&m=<message id>. A link names a
// place in Tether and nothing else. It never picks a recipient, sends, answers
// or attaches a terminal, and it never carries a token, login or query.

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
    if (!["room", "m"].includes(key) || key in found || !isUuid(value)) return { bad: true };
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
export async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {}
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
  document.body.append(box);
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

// The browser address. visit(target) runs for a pasted link, a changed
// fragment, and back or forward.
export function createAddress(visit) {
  let handled;
  const read = () => parseFragment(location.hash);
  function go() {
    const target = read();
    if (target) visit(target);
  }
  // A changed fragment fires both events. The same link again fires only the first.
  addEventListener("popstate", () => {
    handled = location.hash;
    go();
  });
  addEventListener("hashchange", () => {
    if (handled !== location.hash) go();
    handled = undefined;
  });
  function write(room, message, replace) {
    if (!isUuid(room) || (message && !isUuid(message))) return;
    const next = fragment(room, message);
    if (location.hash === next) return;
    try { history[replace ? "replaceState" : "pushState"](null, "", location.href.split("#")[0] + next); } catch {}
  }
  return { read, push: (room, message) => write(room, message, false), replace: room => write(room, null, true) };
}
