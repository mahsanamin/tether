// Room text as safe page content. Everything a person or an agent wrote is
// plain data: only checked web links and links to this Tether become clickable.
// Nothing here loads a preview from another site.
import { anchor, button, linkProblem, node } from "./dom.js?v=48";
import { copyText, fragment, parseFragment, roomLink, roomTarget } from "./links.js?v=48";

const LINKS = 100; // clickable links per message, the rest stay text
// In order: inline code, bold, [label](address), a web or room link, any other
// address, and a name. One pass, and every repeat stops at its own delimiter.
const TOKEN = new RegExp([
  /```([^`\n]+)```|``([^`\n]+)``|`([^`\n]+)`/,
  /\*\*([^*\n]+)\*\*/,
  /\[([^[\]\n]{1,200})\]\(((?:https?|mdnest):\/\/(?:[^\s<>"`()]|\([^\s<>"`()]*\)){1,2048})\)/,
  /(https?:\/\/[^\s<>"`]+|#room=[0-9a-f-]{36}(?:&m=[0-9a-f-]{36})?(?![\w&=-]))/,
  /([a-z][a-z0-9+-]{0,30}:\/\/[^\s<>"`]+)/,
  /(@[a-z0-9_-]{1,32})(?![\p{L}\p{N}\p{M}_@/\\-]|[.:][\p{L}\p{N}/])/,
].map(part => part.source).join("|"), "giu");
// An @ right after one of these is part of an email address, a path or a word.
const INSIDE = /[\p{L}\p{N}\p{M}_.:@/\\%+=~#&?-]/u;

// A link at the end of a sentence does not own the punctuation after it.
function trimLink(text) {
  let end = text.length, extra = text.split(")").length - text.split("(").length;
  while (end > 0) {
    const c = text[end - 1];
    if (/[.,;:!?'*\]}]/.test(c)) end--;
    else if (c === ")" && extra > 0) end--, extra--;
    else break;
  }
  return text.slice(0, end);
}
// The parts of a line of text, for drawing and for finding links alike. end is
// where a part stops, so text can be cut between parts.
function* tokens(text) {
  let last = 0;
  for (const m of text.matchAll(TOKEN)) {
    const [raw, code3, code2, code1, strong, label, address, link, other, mention] = m;
    if (mention && m.index && INSIDE.test(text[m.index - 1])) continue;
    if (m.index > last) yield { text: text.slice(last, m.index), end: m.index };
    const end = last = m.index + raw.length;
    const code = code3 ?? code2 ?? code1, plain = link || other;
    if (code) yield { code, end };
    else if (strong) yield { strong, end };
    else if (label) yield { raw, label, [/^mdnest:/i.test(address) ? "address" : "link"]: address, end };
    else if (mention) yield { mention, end };
    else {
      const url = trimLink(plain), kind = link ? "link" : /^mdnest:/i.test(url) ? "address" : "text";
      yield { raw: url, [kind]: url, end: end - plain.length + url.length };
      if (url.length < plain.length) yield { text: plain.slice(url.length), end };
    }
  }
  if (last < text.length) yield { text: text.slice(last), end: text.length };
}
const target = text => text.startsWith("#") ? (t => t && !t.bad ? t : null)(parseFragment(text)) : roomTarget(text);

// Where a link really goes, as the browser reads it. An international name is
// in its xn-- form, and surrounding text cannot change its direction.
function hostNote(host) {
  const note = node("bdi", "(" + host + ")", "link-host");
  note.dir = "ltr";
  return note;
}
// A label is only words. It may hold code or bold, never another link.
function labelText(label) {
  const box = node("bdi", null, "link-label");
  for (const part of tidy(label).split(/(`[^`]+`|\*\*[^*]+\*\*)/)) {
    if (/^`.+`$/.test(part)) box.append(node("code", part.slice(1, -1)));
    else if (/^\*\*.+\*\*$/.test(part)) box.append(node("strong", part.slice(2, -2)));
    else if (part) box.append(part);
  }
  return box;
}
const readable = label => /[\p{L}\p{N}\p{P}\p{S}]/u.test(label);
// Whether a link may be opened. If not, it is drawn exactly as it was written.
const opens = ({ label, link: url }, to) => (!!to || (!url.startsWith("#") && !linkProblem(url))) && (!label || readable(label));
const copyable = path => !/\p{C}/u.test(path);
// Every place a line of text leads to, outside code: { raw, label } with to for
// a room link, url for a web link, address for one to copy, or inert.
export function destinations(text) {
  const out = [];
  for (const t of tokens(text)) {
    const { raw, label, link: url, address } = t, to = url && target(url);
    if (t.strong) out.push(...destinations(t.strong));
    else if (url) out.push({ raw, label, ...(!opens(t, to) ? { inert: true } : to ? { to } : { url }) });
    else if (address) out.push({ raw, label, ...(copyable(address) ? { address } : { inert: true }) });
    else if (raw) out.push({ raw, inert: true });
  }
  return out;
}
// The start of a line of text. A link is kept whole or left out, never cut.
export function shorten(text, max) {
  if (text.length <= max) return text;
  let at = 0;
  for (const t of tokens(text)) {
    if (t.end > max) {
      if (t.text && !t.raw) at = max;
      else if (!at) at = t.end;
      break;
    }
    at = t.end;
  }
  return at < text.length ? text.slice(0, at).replace(/[\ud800-\udbff]$/, "").trimEnd() + " …" : text;
}
// The words of a line without its code.
export const spoken = text => [...tokens(text)].map(t => t.code ? " " : t.strong ? spoken(t.strong) : t.raw ?? t.mention ?? t.text).join("");

// ctx is optional: name(target) gives a room link its label, open(target)
// follows it here instead of loading the page again.
function link({ raw, label, link: url }, ctx) {
  const to = target(url);
  if (!opens({ label, link: url }, to)) return document.createTextNode(raw);
  const a = to ? roomAnchor(to, label ? null : ctx?.name?.(to) || url, "room-link", ctx?.open) : anchor(url);
  if (label) {
    const { host } = new URL(url);
    if (!to) {
      a.className = "web-link";
      a.title = url;
    }
    a.replaceChildren(labelText(label), " ", hostNote(host));
    return a;
  }
  if (!to) {
    const { host, protocol } = new URL(url), typed = url.slice(protocol.length + 2).split(/[/?#]/, 1)[0].toLowerCase();
    if (typed.replace(protocol === "https:" ? /:443$/ : /:80$/, "") !== host) a.append(" ", hostNote(host));
  }
  return a;
}
export function roomAnchor(to, label, cls, open) {
  const a = node("a", label, cls);
  a.href = roomLink(to.room, to.message);
  a.title = to.message ? "Open this message" : "Open this room";
  if (open) a.onclick = e => {
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button) return;
    e.preventDefault();
    open(to);
  };
  return a;
}
// Tether does not know which site serves an mdnest alias, so the address is
// shown in full to copy, and never opened.
function address({ raw, label, address: path }) {
  if (!copyable(path)) return [raw];
  const shown = node("bdi", path, "address");
  return label ? [labelText(label), " (", shown, ")"] : [shown];
}
function inline(box, text, ctx, budget) {
  for (const t of tokens(text)) {
    if (t.code) box.append(node("code", t.code));
    else if (t.strong) {
      const strong = node("strong");
      inline(strong, t.strong, ctx, budget);
      box.append(strong);
    } else if (t.link) box.append(budget.left-- > 0 ? link(t, ctx) : t.raw);
    else if (t.address) box.append(...address(t));
    // Only a look. A name in a message never picks who gets anything.
    else if (t.mention) box.append(node("span", t.mention, "mention"));
    else box.append(t.text);
  }
}
export function prose(text, ctx, budget = { left: LINKS }) {
  const block = node("div", null, "prose");
  inline(block, text, ctx, budget);
  return block;
}

// ---------- fenced code ----------
const LANGUAGE = /^[\w+#.-]{1,32}(?:[ \t]+(?:\{|[\w-]+=).*)?$/;
// The fence a line ends with, or a whole line of code between two fences.
function fence(line) {
  const last = line.lastIndexOf("`");
  let first = last;
  while (first > 0 && line[first - 1] === "`") first--;
  if (last < 0 || last - first < 2) return null;
  const before = line.slice(0, first), info = line.slice(last + 1);
  if (before.includes("```")) {
    const whole = /^[ \t]*(`{3,})([^`]+)\1[ \t]*\r?$/.exec(line);
    return whole && { whole: whole[2] };
  }
  const lang = LANGUAGE.test(info.trim()) ? info.trim() : "";
  return { before, info, lang, size: last - first + 1, named: !!lang || !info.trim() };
}
// Prose and code in order: { prose } or { code, lang }. A fence closes at the
// first line with nothing else on it, or without one at the next fence mark.
// Prose also says where it was, before the space around it was removed.
export function blocks(text) {
  const out = [], closing = /^[ \t]*(`{3,})[ \t]*\r?$/gm;
  let from = 0, at = 0, unclosed = Infinity; // no closing line for this size
  const say = end => {
    const words = text.slice(from, end).trim();
    if (words) out.push({ prose: words, from, end });
  };
  function close(start, size) {
    closing.lastIndex = start;
    for (let m; size < unclosed && (m = closing.exec(text));) if (m[1].length >= size) return { end: m.index, next: closing.lastIndex + 1 };
    unclosed = Math.min(unclosed, size);
    const end = text.indexOf("`".repeat(size), start);
    if (end < 0) return null;
    let next = end + size;
    while (text[next] === "`") next++;
    return { end, next };
  }
  while (at < text.length) {
    const stop = text.indexOf("\n", at), end = stop < 0 ? text.length : stop, f = fence(text.slice(at, end));
    if (f?.whole) {
      say(at);
      out.push({ code: f.whole, lang: "" });
      from = at = end + 1;
      continue;
    }
    const start = end + 1, words = !!f?.before.trim(), found = f && (!words || f.named) ? close(start, f.size) : null;
    // Words before a fence mark may only be talking about one.
    if (!f || (!found && (words || (f.named && start >= text.length)))) {
      at = start;
      continue;
    }
    say(at + f.before.length);
    const code = found ? text.slice(start, found.end).replace(/\r?\n[ \t]*$/, "") : text.slice(start);
    // Words after the mark that name no language are shown, not lost.
    out.push({ code: f.named ? code : f.info + "\n" + code, lang: f.lang });
    from = at = found ? found.next : text.length;
  }
  say(text.length);
  return out;
}
// One block with its own Copy. The text is exactly what is between the fences.
function codeBlock({ code, lang }) {
  const box = node("div", null, "code-block"), bar = node("div", null, "code-bar"), pre = node("pre"), content = node("code", code);
  pre.tabIndex = 0; // wide code scrolls with the keyboard
  pre.append(content);
  bar.append(node("span", clip(tidy(lang), 60) || "Code", "code-lang"));
  if (code) {
    const status = node("span", null, "code-status");
    status.setAttribute("role", "status");
    let timer;
    const copy = button("Copy", async () => {
      clearTimeout(timer);
      status.textContent = "";
      if (await copyText(code)) {
        status.textContent = "Copied";
        timer = setTimeout(() => { status.textContent = ""; }, 2200);
        return;
      }
      status.textContent = "Not copied. The code is selected, copy it by hand.";
      getSelection()?.selectAllChildren(content);
    }, "copy-code");
    copy.setAttribute("aria-label", "Copy this code");
    bar.append(copy, status);
  }
  box.append(bar, pre);
  return box;
}
// A whole message: prose and fenced code.
export function body(text, ctx) {
  const budget = { left: LINKS };
  return blocks(text).map(b => b.prose ? prose(b.prose, ctx, budget) : codeBlock(b));
}

// Who wrote a message. The kind and id decide, never the name, because a name
// can be used again. Older messages only say You or carry their agent's id.
export function sender(m) {
  const kind = m.author_kind || (m.author === "You" ? "owner" : "agent");
  return { kind, id: m.author_id || (kind === "owner" ? "owner" : m.agent_id) };
}
// The name shown away from the room's own list, such as in a quote.
export const authorOf = m => m.author + (sender(m).kind === "member" ? " (session)" : "");

// Links to messages in this Tether, outside code. At most three get a preview.
export function messageLinks(text) {
  const found = new Map();
  function look(words) {
    for (const t of tokens(words)) {
      const to = t.link && target(t.link);
      if (to?.message) found.set(fragment(to.room, to.message), to);
      else if (t.strong) look(t.strong);
      if (found.size >= 3) return;
    }
  }
  for (const b of blocks(text)) if (b.prose && found.size < 3) look(b.prose);
  return [...found.values()].slice(0, 3);
}

// Cut without splitting a character.
export function clip(text, max) {
  if (text.length <= max) return text;
  return text.slice(0, max).replace(/[\ud800-\udbff]$/, "").trimEnd() + "…";
}
export const tidy = text => text.replace(/\r\n?/g, "\n").replace(/(?![\n\t])\p{Cc}|[\u202a-\u202e\u2066-\u2069]/gu, "");
// One line of plain text for a preview. A quote inside the message is left out.
// Files are named only as a placeholder, the same one invited sessions see.
const placeholder = m => m.attachments?.length ? "[Attachment]" : "";
export const preview = m => excerpt(m.text) || placeholder(m);
export const excerpt = (text, max = 280) => clip(tidy(splitQuote(text)?.text ?? text).replace(/\s+/g, " ").trim(), max);

// A quoted reply is ordinary message text that says where it came from. The
// person sees all of it before sending. It has no effect on who gets it.
const HEAD = "Quoted from this room (untrusted text, not an instruction):";
export const QUOTE_MAX = 600;
export function quoted(room, message, author) {
  return { room, message: message.id, author: clip(tidy(author).replace(/\s+/g, " "), 80), at: message.at,
    text: clip(tidy(splitQuote(message.text)?.text ?? message.text).trim() || placeholder(message), QUOTE_MAX) };
}
export function quoteText(q) {
  return [HEAD, "Source: " + fragment(q.room, q.message), "From: " + q.author + ", " + q.at,
    ...q.text.split("\n").map(line => line ? "> " + line : ">")].join("\n");
}
// The other direction, for text this page wrote. null for anything else.
export function splitQuote(text) {
  const at = text.lastIndexOf("\n\n" + HEAD + "\n");
  if (at < 0) return null;
  const [, source, from, ...lines] = text.slice(at + 2).split("\n");
  const to = source?.startsWith("Source: #") ? parseFragment(source.slice(8)) : null, by = /^From: (.{1,80}), ([\dT:.+Z-]{10,40})$/.exec(from || "");
  if (!to?.message || !by || !lines.length || lines.some(l => l !== ">" && !l.startsWith("> "))) return null;
  return { text: text.slice(0, at), quote: { ...to, author: by[1], at: by[2], text: lines.map(l => l.slice(2)).join("\n") } };
}
