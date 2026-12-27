// Small helpers shared by the Rooms modules.

export const el = id => document.getElementById(id);

// Mobile browsers can briefly report a collapsed viewport or a keyboard
// offset from the previous orientation. Never size the app to that rectangle.
export function visibleViewport() {
  const v = window.visualViewport;
  if (!v || Math.abs(v.scale - 1) > 0.01 || !(innerHeight > 0) || !(v.height > 0)) return null;
  const height = Math.min(innerHeight, v.height);
  return { height, top: Math.max(0, Math.min(v.offsetTop || 0, innerHeight - height)) };
}

export function node(tag, text, cls) {
  const item = document.createElement(tag);
  if (text != null) item.textContent = text;
  if (cls) item.className = cls;
  return item;
}
export function button(text, click, cls) {
  const b = node("button", text, cls);
  b.type = "button";
  b.onclick = click;
  return b;
}
export function options(select, pairs, value) {
  select.replaceChildren(...pairs.map(([id, label]) => new Option(label, id)));
  if (pairs.some(([id]) => id === value)) select.value = value;
}
export function uuid() {
  // Private HTTP origins may not expose randomUUID.
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  return Array.from(bytes, (v, i) =>
    ([4, 6, 8, 10].includes(i) ? "-" : "") + v.toString(16).padStart(2, "0")).join("");
}
export const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

// Why a link cannot be saved, or an empty string. The server checks the same.
export function linkProblem(text) {
  const wrong = "Enter a full web link that starts with https:// or http://.";
  if (text.length > 2048) return "This link is too long.";
  if (!/^https?:\/\/[^/?#]/i.test(text) || /[\s\\\p{C}]/u.test(text)) return wrong;
  try {
    const url = new URL(text);
    if (url.username || url.password) return "Remove the login from this link.";
    return url.hostname ? "" : wrong;
  } catch { return wrong; }
}
// Saved links are plain data. Only a checked web address becomes clickable.
export function anchor(text) {
  if (linkProblem(text)) return node("span", text);
  const a = node("a", text);
  a.href = text;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  return a;
}

// Copy a read-only field. Private HTTP pages may have no clipboard, so the
// text is selected for a manual copy instead.
export async function copyField(input, trigger, label) {
  let done = "Copied";
  try {
    await navigator.clipboard.writeText(input.value);
  } catch {
    input.focus();
    input.select();
    done = "Selected, copy it now";
  }
  trigger.textContent = done;
  setTimeout(() => { trigger.textContent = label; }, 2500);
}
