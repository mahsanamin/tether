// What the conversation of the open room says about results and links. It only
// reads the messages this page already has. Besides explicit reports, agents
// and joined sessions can share an Android build by linking the file itself.
// Nothing here visits a link or changes the details the owner keeps.
import { anchor, button, el, node } from "./dom.js?v=100";
import { byline } from "./conversation.js?v=100";
import { isRaster } from "./files.js?v=100";
import { fragment, isUuid } from "./links.js?v=100";
import { blocks, clip, destinations, preview, prose, sender, shorten, splitQuote, spoken } from "./turns.js?v=100";

const REPORT = /^ {0,3}(?:[-*+•](?: {1,4}|\t))?Work (outcome|discarded):[ \t]*(\S[^\n]*)$/i;
const QUOTE = /^[ \t]*(?:(?:[-*+•]|\d{1,9}[.)])[ \t]+)*>/;
export const KEPT = 100; // messages a room keeps
const MOST = 100; // reports and links read from one message
export const OUTPUTS = 20; // linked files the server can keep with a message
const TEXT = 400, PAGE = 20, WRITERS = 4, RECENT = 3;

// ---------- reading one message ----------
// Inline code can run over a line end. Cover it, so no line in it is a report.
function cover(text) {
  const runs = [...text.matchAll(/`+|\n[ \t]*(?=\n)|\n[ \t]*(?:[-*+•>#]|\d{1,9}[.)])/g)], close = [], next = new Map();
  for (let i = runs.length - 1; i >= 0; i--) {
    const [mark] = runs[i];
    if (mark[0] !== "`") {
      next.clear(); // a new paragraph, list item or quote
      continue;
    }
    close[i] = next.get(mark.length);
    next.set(mark.length, i);
  }
  let out = "", at = 0;
  for (let i = 0; i < runs.length; i++) {
    if (close[i] === undefined) continue;
    const from = runs[i].index, last = runs[close[i]], end = last.index + last[0].length, code = text.slice(from, end);
    if (code.includes("\n")) {
      out += text.slice(at, from) + code.replace(/[^\n]/g, "`");
      at = end;
    }
    i = close[i];
  }
  return out + text.slice(at);
}
// Two results without a link are the same when their words are.
const plain = text => text.normalize("NFKC").replace(/\*\*|`|\p{Cf}/gu, "").replace(/\s+/g, " ").trim().toLowerCase();
// One name for the same destination. Pages of one pull request on github.com
// and links to one ticket on the same site belong together. Nothing else does.
function identity(d) {
  if (d.address) return "address:" + d.address;
  if (d.to) return "room:" + fragment(d.to.room, d.to.message);
  const { origin, pathname, href } = new URL(d.url);
  const pull = origin === "https://github.com" && /^\/([\w.-]+\/[\w.-]+)\/pull\/([1-9]\d*)(?:\/|$)/.exec(pathname);
  if (pull) return "pull:" + pull[1].toLowerCase() + "#" + pull[2];
  const ticket = /^\/browse\/([a-z][a-z0-9_]*-\d+)\/?$/i.exec(pathname);
  return ticket ? "ticket:" + origin + "/" + ticket[1].toUpperCase() : href;
}
// An mdnest address may start with @, but never holds a login.
const useful = d => !d.inert && (!d.address || /^mdnest:\/\/@?[^@:/]+(?:\/|$)/i.test(d.address));

// { items, cut }: the reports and links of a message in the order written.
export function scan(raw) {
  const whole = raw.replace(/\r\n?/g, "\n"), text = splitQuote(whole)?.text ?? whole;
  const items = [], reported = new Set(), linked = new Map();
  let cut = false, tilde = 0;
  function put(item) {
    const last = items.findLast(other => other.key === item.key);
    let key;
    if (item.kind === "link") {
      key = item.key + "\n" + item.dest.raw;
      const earlier = linked.get(key);
      if (earlier) {
        if (item.direct && !earlier.direct) Object.assign(earlier, item);
        return;
      }
    } else if (last?.kind === item.kind && last.words === item.words) return;
    if (items.length >= MOST) {
      cut = true;
      return;
    }
    items.push(item);
    if (item.kind === "link") linked.set(key, item);
    else reported.add(item.key);
  }
  for (const part of blocks(text)) {
    if (!part.prose) continue;
    const own = text.slice(part.from, part.end), lines = own.split("\n"), seen = cover(own).split("\n");
    let quoting = false; // a line right under a quoted one still belongs to it
    lines.forEach((line, i) => {
      const fence = /^ {0,3}(~{3,})([^~]*)$/.exec(line);
      if (tilde) {
        if (fence && fence[1].length >= tilde && !fence[2].trim()) tilde = 0;
        return;
      }
      if (fence) {
        tilde = fence[1].length;
        return;
      }
      const mark = QUOTE.exec(line);
      if (mark) quoting = !!line.slice(mark[0].length).replace(/^[\s>]+/, "");
      else if (!line.trim() || /^[ \t]*(?:[-*+•]|\d{1,9}[.)]|#{1,6})[ \t]/.test(line)) quoting = false;
      const quoted = !!mark || quoting, starts = i > 0 || !part.from || text[part.from - 1] === "\n";
      const found = !quoted && starts && REPORT.test(seen[i]) && REPORT.exec(line);
      if (!found) {
        const direct = !quoted && starts && !/^(?: {4}| {0,3}\t)/.test(line);
        for (const dest of destinations(seen[i])) if (useful(dest)) put({ kind: "link", key: identity(dest), dest, quoted, direct });
        return;
      }
      const words = found[2].trim(), said = spoken(words);
      if (!/[\p{L}\p{N}\p{So}]/u.test(said)) return; // empty, or only code
      const all = destinations(words), good = all.filter(useful), kind = found[1].toLowerCase();
      const report = { kind, words: plain(words), text: shorten(words, TEXT), inert: good.length < all.length || said.includes("](") && !good.length };
      if (!good.length) put({ ...report, key: "text:" + report.words });
      for (const [key, dest] of new Map(good.map(d => [identity(d), d]))) put({ ...report, key, dest });
    });
  }
  return { items: items.filter(item => item.kind !== "link" || !reported.has(item.key)), cut };
}

function contributor(m) {
  const { kind, id } = sender(m);
  return !!id && (kind === "agent" || kind === "member");
}
function* sources(reading) {
  for (const { dest, direct, kind } of reading.items) {
    if ((direct || kind === "outcome") && dest?.url?.startsWith("https://")) yield dest.url;
  }
}
// Match the exact URL in this message, never a filename, another post or a
// normalized URL. A processed image may have a different name and format.
export function linkedFiles(m, reading) {
  const files = new Map();
  if (!contributor(m) || !Array.isArray(m.artifacts) || !m.artifacts.length) return files;
  const offered = new Map();
  for (const f of m.artifacts.slice(0, OUTPUTS)) {
    if (!isUuid(f?.id) || f.status !== "available" || typeof f.filename !== "string" || !f.filename
      || !Number.isSafeInteger(f.size_bytes) || f.size_bytes <= 0
      || !(f.preview === false || f.preview === true && isRaster(f.media_type))) continue;
    offered.set(f.source_url, f);
  }
  for (const url of sources(reading || scan(m.text))) if (offered.has(url)) files.set(url, offered.get(url));
  return files;
}
// A file picker supplies only the basename. Refuse ambiguous destinations,
// even when one of two identically named files already has a copy.
export function missingFiles(m) {
  const names = new Map();
  if (!contributor(m)) return names;
  for (const url of new Set(sources(scan(m.text)))) {
    const name = url.split("/").at(-1);
    if (name.length > 120 || !/^https:\/\/[a-z0-9.-]+(?::\d{1,5})?\/(?:[a-z0-9_+~.-]+\/)*[a-z0-9_-][a-z0-9_.-]*\.(?:apk|png|jpe?g|gif|webp)$/i.test(url)) continue;
    names.set(name, names.has(name) ? null : url);
  }
  const kept = Array.isArray(m.artifacts) ? m.artifacts : [];
  for (const [name, url] of names) {
    const old = kept.find(f => f?.source_url === url);
    if (!url || (!old && kept.length >= OUTPUTS) || old?.status === "available" && (old.expires_at === null || Date.parse(old.expires_at) > Date.now())) names.delete(name);
  }
  return names;
}
const build = dest => /^https:\/\//i.test(dest?.url) && /\/[^/]+\.(apk|aab)$/i.test(new URL(dest.url).pathname);

// ---------- the whole room ----------
// The start of an id, long enough to differ from the others.
export function shortId(id, others) {
  let n = 6;
  while (n < id.length && others.some(other => other.startsWith(id.slice(0, n)))) n++;
  return id.slice(0, n);
}
// Who wrote each message, in order. The same name can belong to two writers, so
// ids are compared, never names.
export function writers(r) {
  const names = new Map();
  const people = r.messages.map((m, i) => {
    const { kind, id } = sender(m), by = byline(m, r), known = !!id;
    const who = { key: known ? kind + ":" + id : "message:" + i, id: id || "", name: by.self ? "You" : known ? by.label : m.author, tag: known ? by.tag : "writer not recorded" };
    if (known) names.set(who.name + "\n" + who.tag, (names.get(who.name + "\n" + who.tag) || new Set()).add(id));
    return who;
  });
  for (const who of people) {
    const twins = [...names.get(who.name + "\n" + who.tag) || []].filter(id => id !== who.id);
    if (!who.id || !twins.length) continue;
    who.tag = [who.tag, "ID " + shortId(who.id, twins)].filter(Boolean).join(", ");
  }
  return people;
}
// Threads of statements about the same thing. The newest report of each writer
// stands beside those of others, and all earlier ones stay in the history.
// scanned keeps the reading of unchanged messages.
export function collect(r, scanned = new Map()) {
  const threads = new Map(), kept = new Map(), holding = new Set(), people = writers(r);
  let order = 0, cut = false;
  r.messages.forEach((m, i) => {
    const old = scanned.get(m.id || i), found = old?.text === m.text ? old : { text: m.text, ...scan(m.text) };
    kept.set(m.id || i, found);
    cut ||= found.cut;
    if (m.id && found.items.length) holding.add(m.id);
    const files = linkedFiles(m, found), outputs = contributor(m) && new Set();
    for (const item of found.items) {
      if (!threads.has(item.key)) threads.set(item.key, { key: item.key, entries: [], now: new Map() });
      const t = threads.get(item.key), entry = { ...item, message: m.id, at: m.at, who: people[i], order: order++ };
      if (outputs && item.direct && build(item.dest) && !outputs.has(item.key)) {
        outputs.add(item.key);
        Object.assign(entry, { kind: "outcome", implicit: true, words: plain(item.dest.raw), text: item.dest.raw });
      }
      if (entry.kind !== "link") {
        const file = files.get(item.dest?.url);
        if (file && !file.preview && entry.kind === "outcome") entry.file = file;
        const before = t.now.get(entry.who.key);
        entry.change = !before ? "" : before.kind !== entry.kind ? (entry.kind === "outcome" ? "restored" : "") : before.words === entry.words ? "repeated" : "updated";
        entry.alone = entry.kind === "discarded" && !t.entries.some(e => e.kind === "outcome");
        t.now.set(entry.who.key, entry);
      }
      t.entries.push(entry);
    }
  });
  const results = [], links = [];
  for (const t of threads.values()) {
    const now = [...t.now.values()].sort((a, b) => b.order - a.order), kinds = new Set(now.map(e => e.kind));
    t.state = kinds.size > 1 ? "mixed" : now[0]?.kind || "link";
    if (now.length) results.push({ ...t, now, last: now[0].order });
    // Unmarked builds remain ordinary references in Links too. An explicit
    // report still owns its thread, including any earlier mentions.
    if (!now.length || t.entries.every(e => e.kind === "link" || e.implicit)) {
      const entries = now.length ? t.entries.map(e => ({ ...e, kind: "link", change: "", file: undefined })) : t.entries;
      const label = entries.findLast(e => e.dest.label) || entries.at(-1);
      links.push({ key: t.key, entries, state: "link", now: [label], last: entries.at(-1).order });
    }
  }
  const rank = { outcome: 0, mixed: 1, discarded: 2, link: 3 };
  for (const list of [results, links]) list.sort((a, b) => rank[a.state] - rank[b.state] || b.last - a.last);
  scanned.clear();
  for (const [key, found] of kept) scanned.set(key, found);
  return { results, links, cut, messages: holding, people };
}

// ---------- the views inside Work ----------
const plural = (n, what) => n + " " + what + (n === 1 ? "" : "s");
const KINDS = { outcome: "Outcome", discarded: "Discarded", link: "Link" };
const GROUPS = { outcome: "Reported outcomes", mixed: "Reports that disagree", discarded: "Reported as discarded" };
export function said(at) {
  const d = new Date(at), time = node("time");
  if (Number.isNaN(d.getTime())) time.textContent = "Time not recorded";
  else {
    time.textContent = d.toLocaleString([], { day: "numeric", month: "short", ...(d.getFullYear() === new Date().getFullYear() ? {} : { year: "numeric" }), hour: "numeric", minute: "2-digit" });
    time.dateTime = at;
    time.title = d.toLocaleString();
  }
  return time;
}
const put = (item, text) => { if (item.textContent !== text) item.textContent = text; };

// ctx: room(), rooms(), online(), open(target) to show a message or follow a
// room link.
export function createReports(ctx) {
  const panel = el("room-work"), box = el("reports-view"), list = el("reports-list");
  const opened = new Map(); // history left open: thread to how many are shown
  const lost = new Map(); // room to the messages read here, and how many left since
  const tabs = [...el("reports-tabs").children], snippets = new Map();
  let scanned = new Map(), rows = new Map(), found, shown, tab = "details", limit = PAGE, left, before, savedKey, seen = [], names;

  const naming = {
    name(to) {
      const r = ctx.rooms().find(item => item.id === to.room), title = r && (to.message ? "Message in " : "") + "# " + r.title;
      names?.push([to, title]);
      return title;
    },
    open: to => go(to),
  };
  // On a small page the message covers this panel. Come back to the same place.
  function go(to, key) {
    left = { room: shown, top: panel.scrollTop, key, message: to.message, tab, limit };
    ctx.open(to);
    if (!panel.hidden) left = null;
  }
  function source(e, key, label) {
    const by = node("div", null, "report-by");
    if (label) by.append(node("span", label, "report-kind"));
    by.append(node("bdi", e.who.name, "report-who"));
    for (const tag of [e.who.tag, e.quoted && "in a quote"]) if (tag) by.append(node("span", tag, "report-tag"));
    by.append(said(e.at));
    if (e.message) {
      const b = button("See message", () => go({ room: shown, message: e.message }, key), "report-source");
      b.dataset.message = e.message;
      b.setAttribute("aria-label", "See the message from " + e.who.name + ", " + by.querySelector("time").textContent);
      by.append(b);
    } else by.append(node("span", "This message cannot be opened", "report-tag"));
    return by;
  }
  function statement(e, key) {
    const item = node("div", null, "report-entry");
    item.dataset.kind = e.kind;
    const words = prose(e.kind === "link" ? e.dest.raw : e.text, naming);
    words.classList.add("report-text");
    item.append(words);
    if (e.dest?.url && e.dest.label) {
      const address = node("bdi", new URL(e.dest.url).href, "report-address");
      address.dir = "ltr";
      item.append(address);
    }
    if (e.file) item.append(ctx.files.download(e.file, shown, e.message));
    item.append(source(e, key, KINDS[e.kind] + (e.change ? ", " + e.change : "")));
    const hint = e.inert ? "An address here is only text. Tether does not open it."
      : e.dest?.address ? "Select the address to copy it. Tether does not open it." : "";
    if (hint) item.append(node("small", hint, "report-hint"));
    if (e.alone) item.append(node("small", "No earlier outcome for this is in the messages kept here.", "report-hint"));
    return item;
  }

  // The first input is a message, even when the owner later writes a brief.
  // Never infer intent or a summary. Show the writer's own words and source.
  function overview(r) {
    const { messages } = r, { results, links, people } = found;
    const first = messages.findIndex(m => sender(m).kind === "owner");
    const start = first < 0 && !r.brief ? 0 : first;
    const latest = r.context ? -1 : messages.length - 1;
    const excerpts = [], recent = [];
    function excerpt(i, label, showText) {
      const m = messages[i];
      if (!m) return;
      excerpts.push({ label, text: showText ? clip(preview(m), 180) : "", who: people[i], at: m.at, message: m.id });
    }
    const input = first < 0 ? "Earliest available message" : messages.length >= KEPT ? "Earliest available input" : "First input";
    if (start !== latest) excerpt(start, input, !r.brief);
    excerpt(latest, start === latest && first >= 0 ? input + " · Latest update" : "Latest update", true);

    // Only undisputed current outcomes. A single post can name several
    // destinations, or be the very update already quoted above.
    for (const t of results) {
      if (t.state !== "outcome" || recent.length === RECENT) break;
      const e = t.now[0], text = shorten(e.text, 140);
      const same = recent.find(item => item.message === e.message && item.text === text);
      if (same) {
        // A labeled report can include both a build and other destinations.
        if (e.file) same.files.push(e.file);
        continue;
      }
      const existing = e.message && excerpts.find(item => item.message === e.message && item.text);
      if (existing) {
        // A standalone report can serve both purposes. Use the same safe
        // renderer as the full list, never link part of a clipped address.
        const raw = messages.find(m => m.id === e.message).text.trimEnd(), line = REPORT.exec(raw);
        if (e.implicit ? raw.trimStart() === e.text : line && shorten(line[2].trim(), TEXT) === e.text) {
          existing.report = true;
          existing.text = text;
          if (e.file) (existing.files ??= []).push(e.file);
          continue;
        }
        // Leave the clickable build below instead of repeating it and the
        // start of a long list of screenshots in a plain text excerpt.
        const at = e.implicit ? existing.text.indexOf(text) : -1;
        if (at > 0) existing.text = existing.text.slice(0, at).trimEnd() + " …";
        if (!e.implicit && !e.file && existing.text.includes(text)) continue;
      }
      recent.push({ text, report: true, who: e.who, at: e.at, message: e.message, files: e.file ? [e.file] : [] });
    }
    function show(box, list, prefix) {
      const size = Math.max(box.childElementCount, list.length);
      for (let i = 0; i < size; i++) {
        const e = list[i], key = prefix + i, sig = JSON.stringify(e);
        if (snippets.get(key)?.sig === sig) continue;
        const old = snippets.get(key)?.item;
        if (!e) {
          old?.remove();
          snippets.delete(key);
          continue;
        }
        const item = node("div", null, "work-excerpt");
        if (e.label) item.append(node("h5", e.label));
        if (e.report) item.append(prose(e.text, naming));
        else if (e.text) item.append(node("p", e.text));
        for (const file of e.files || []) item.append(ctx.files.download(file, shown, e.message));
        item.append(source(e, key, e.label && e.report ? "Reported outcome" : ""));
        if (old) old.replaceWith(item);
        else box.append(item);
        snippets.set(key, { item, sig });
      }
    }
    show(el("work-excerpts"), excerpts, "excerpt");
    show(el("recent-list"), recent, "recent");
    el("work-recent").hidden = !recent.length;
    const count = state => results.filter(t => t.state === state).length;
    const current = count("outcome"), mixed = count("mixed"), discarded = count("discarded");
    put(el("reports-count"), [current && plural(current, "reported outcome"), mixed && plural(mixed, "disagreement"),
      discarded && discarded + " discarded", links.length && plural(links.length, "link")].filter(Boolean).join(" · ")
      || "No outcomes or links in the messages kept here.");
  }

  // Keep the complete lists the owner saved separate from what was posted.
  function saved(r) {
    const box = el("reports-saved"), links = tab === "links";
    const items = links ? [r.source_url, ...r.links || []].filter(Boolean) : r.outcomes || [];
    const key = JSON.stringify([tab, r.source_url, items]);
    if (key === savedKey) return;
    savedKey = key;
    box.hidden = !items.length;
    const list = node("ul");
    items.forEach((value, i) => {
      const item = node("li");
      if (links && !i && r.source_url) item.append(node("strong", "Source "));
      item.append(links ? anchor(value) : value);
      list.append(item);
    });
    box.replaceChildren(node("h4", links ? "Your saved links" : "Your saved outcomes"), list);
  }

  function card(t) {
    const item = node("article", null, "report"), rest = t.entries.length - Math.min(t.now.length, WRITERS);
    item.dataset.state = t.state;
    item.append(...t.now.slice(0, WRITERS).map(e => statement(e, t.key)));
    if (!rest) return item;
    const history = node("details", null, "report-history"), all = node("div"), entries = [...t.entries].reverse();
    history.append(node("summary", t.state === "link" ? "All " + t.entries.length + " mentions" : "History, " + plural(t.entries.length, "entry").replace("entrys", "entries")), all);
    function fill() {
      const from = all.querySelectorAll(".report-entry").length, to = opened.get(t.key);
      all.querySelector(".report-older")?.remove();
      all.append(...entries.slice(from, to).map(e => statement(e, t.key)));
      if (to < entries.length) all.append(button("Show older", () => {
        opened.set(t.key, to + PAGE);
        fill();
        all.children[to].querySelector(".report-source,a")?.focus({ preventScroll: true });
      }, "report-older"));
    }
    history.open = opened.has(t.key);
    if (history.open) fill();
    history.ontoggle = () => {
      if (!history.open) opened.delete(t.key);
      else if (!opened.has(t.key)) {
        opened.set(t.key, PAGE);
        if (!all.firstChild) fill();
      }
    };
    item.append(history);
    return item;
  }

  // Only what changed is drawn again, so a selection, focus, open history and
  // the place being read survive other news.
  const offset = item => item.getBoundingClientRect().top - panel.getBoundingClientRect().top;
  function draw(threads) {
    const next = new Map(), focus = document.activeElement, mine = list.contains(focus) ? focus.closest(".report") : null;
    // The first item in view that is still there afterwards keeps its place.
    const held = panel.scrollTop > 0 ? [...list.querySelectorAll(".report")].map(item => [item, offset(item)]).filter(([item, top]) => top + item.offsetHeight > 0) : [];
    let at = list.firstChild, group;
    function place(key, sig, make) {
      let row = rows.get(key);
      if (!row || row.sig !== sig || row.names.some(([to, title]) => naming.name(to) !== title)) {
        const old = row?.item;
        names = [];
        row = { sig, item: make(), names };
        names = undefined;
        if (old) {
          if (at === old) at = at.nextSibling;
          if (old === mine) row.focus = focus;
          old.remove();
        }
      }
      if (row.item === at) at = at.nextSibling;
      else list.insertBefore(row.item, at);
      if (row.focus) {
        const from = row.focus.dataset.message, same = from ? '[data-message="' + from + '"]' : row.focus.localName;
        (row.item.querySelector(same) || row.item.querySelector("button,summary"))?.focus({ preventScroll: true });
        delete row.focus;
      }
      next.set(key, row);
    }
    for (const t of threads.slice(0, limit)) {
      if (GROUPS[t.state] && t.state !== group) {
        group = t.state;
        const text = GROUPS[group] + " (" + threads.filter(o => o.state === group).length + ")";
        place("group " + group, text, () => node("h5", text));
      }
      place("thread " + t.key, JSON.stringify([t.state, t.entries.map(e => [e.kind, e.text, e.dest, e.quoted, e.change, e.alone, e.message, e.at, e.who, e.file])]), () => card(t));
    }
    while (at) {
      const gone = at;
      at = at.nextSibling;
      gone.remove();
    }
    rows = next;
    const same = held.find(([item]) => item.isConnected);
    if (same) panel.scrollTop += offset(same[0]) - same[1];
    el("reports-more").hidden = threads.length <= limit;
    put(el("reports-more"), "Show more, " + (threads.length - limit) + " left");
  }

  for (const b of tabs) b.onclick = () => choose(b.dataset.tab, b);
  el("all-outcomes").onclick = e => choose("results", e.currentTarget);
  el("reports-tabs").onkeydown = e => {
    const i = tabs.indexOf(e.target);
    const to = { ArrowRight: tabs[(i + 1) % tabs.length], ArrowLeft: tabs.at(i - 1), Home: tabs[0], End: tabs.at(-1) }[e.key];
    if (to && !e.altKey && !e.metaKey && !e.ctrlKey) {
      e.preventDefault();
      to.focus();
    }
  };
  el("reports-more").onclick = () => {
    const from = limit;
    limit += PAGE;
    update(true);
    list.querySelectorAll(".report")[from]?.querySelector("a,button,summary")?.focus({ preventScroll: true });
  };

  function notes(r) {
    const watch = lost.get(r.id) || { messages: new Set(), gone: 0 }, now = new Set(r.messages.map(m => m.id));
    for (const id of watch.messages) if (!now.has(id)) watch.messages.delete(id), watch.gone++;
    for (const id of found.messages) watch.messages.add(id);
    lost.set(r.id, watch);
    return [!ctx.online() && "Offline. This is what this page last received.",
      r.messages.length >= KEPT && "A room keeps only its latest " + r.messages.length + " messages. Earlier input, outcomes and links may be missing.",
      watch.gone && plural(watch.gone, "message") + " with results or links left the room's history since you opened this page.",
      found.cut && "A message here has more than " + MOST + " results and links. Open the message to see the rest."].filter(Boolean).join(" ");
  }
  function update(force) {
    const r = ctx.room(), next = [r.messages, r.agents, r.members, ctx.rooms(), ctx.online(), tab];
    if (!force && next.every((item, i) => item === seen[i])) return;
    if (r.messages !== seen[0] || r.agents !== seen[1] || r.members !== seen[2] || !found) found = collect(r, scanned);
    seen = next;
    const note = notes(r);
    put(el("reports-note"), note);
    el("reports-note").hidden = !note;
    if (tab === "details") return overview(r);
    saved(r);
    const threads = found[tab], open = (r.status || "open") === "open";
    put(el("reports-title"), "From # " + r.title);
    put(el("reports-about"), tab === "links" ? "Links mentioned in messages. Tether never visits them. Links in labeled reports stay under Outcomes."
      : "Reported results and Android builds shared by agents and sessions. Tether does not verify them or change your details.");
    el("reports-empty").hidden = threads.length > 0;
    put(el("reports-empty"), tab === "links" ? (found.results.length ? "No other links in the messages kept here." : "No links in the messages kept here.")
      : "No results reported here." + (open ? " To report one, start a line in a message with “Work outcome:” or “Work discarded:”, then the result or its link." : ""));
    draw(threads);
  }
  function view(id) {
    tab = id;
    box.hidden = id === "details";
    if (!box.hidden) panel.dataset.view = "reports";
    else delete panel.dataset.view;
    for (const b of tabs) b.setAttribute("aria-pressed", String(b.dataset.tab === id));
  }
  function clear() {
    view("details");
    opened.clear();
    rows.clear();
    snippets.clear();
    list.replaceChildren();
    el("work-excerpts").replaceChildren();
    el("recent-list").replaceChildren();
    el("reports-saved").replaceChildren();
    savedKey = left = before = null;
    limit = PAGE;
  }
  // User choices push exactly once. Reload and browser history just display
  // the requested panel. Escape returns to where the overview was left.
  const active = () => tabs.find(b => b.dataset.tab === tab);
  function choose(id, trigger) {
    if (tab === id) return;
    if (tab === "details") before = { top: panel.scrollTop, trigger };
    limit = PAGE;
    view(id);
    update();
    ctx.panel(tab);
    panel.scrollTop = id === "details" ? before?.top || 0 : 0;
    (id === "details" && trigger?.getClientRects().length ? trigger : active()).focus({ preventScroll: true });
  }
  function back() {
    if (tab === "details") return false;
    choose("details", before?.trigger?.isConnected ? before.trigger : el("reports-back"));
    return true;
  }

  return {
    back, choose, panel: () => tab,
    // The panel is open and shows this room.
    render(r) {
      if (shown !== r.id) {
        shown = r.id;
        clear();
        scanned = new Map();
        found = null;
      }
      update();
    },
    close() { view("details"); },
    open(destination) {
      const from = left?.room === shown && (!destination || destination === left.tab) ? left : null;
      left = null;
      if (!from) before = null;
      limit = from?.limit || PAGE;
      view(from?.tab || destination || "details");
      update();
      panel.scrollTop = from?.top || 0;
      const item = from && (tab === "details" ? snippets.get(from.key) : rows.get("thread " + from.key))?.item;
      const back = item && [...item.querySelectorAll(".report-source")].find(b => b.dataset.message === from.message);
      (back || (tab === "details" ? el("work-title") : active())).focus({ preventScroll: true });
    },
    forget(ids) { for (const id of lost.keys()) if (!ids.has(id)) lost.delete(id); },
  };
}
