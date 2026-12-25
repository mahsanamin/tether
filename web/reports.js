// What the conversation of the open room says about results and links. It only
// reads the messages this page already has. A result counts when someone wrote
// a line that starts with "Work outcome:" or "Work discarded:". Nothing here
// judges a text, opens or checks a link, saves, sends, or touches the details
// the owner keeps.
import { button, el, node } from "./dom.js?v=63";
import { byline } from "./conversation.js?v=63";
import { fragment } from "./links.js?v=63";
import { blocks, destinations, prose, sender, shorten, splitQuote, spoken } from "./turns.js?v=63";

const REPORT = /^ {0,3}(?:[-*+•](?: {1,4}|\t))?Work (outcome|discarded):[ \t]*(\S[^\n]*)$/i;
const QUOTE = /^[ \t]*(?:(?:[-*+•]|\d{1,9}[.)])[ \t]+)*>/;
export const KEPT = 100; // messages a room keeps
const MOST = 100; // reports and links read from one message
const TEXT = 400, PAGE = 20, WRITERS = 4;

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
  const items = [], reported = new Set(), linked = new Set();
  let cut = false, tilde = 0;
  function put(item) {
    const last = items.findLast(other => other.key === item.key);
    if (item.kind !== "link" ? last?.kind === item.kind && last.words === item.words : linked.has(item.key + "\n" + item.dest.raw)) return;
    if (items.length >= MOST) {
      cut = true;
      return;
    }
    items.push(item);
    if (item.kind === "link") linked.add(item.key + "\n" + item.dest.raw);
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
        for (const dest of destinations(seen[i])) if (useful(dest)) put({ kind: "link", key: identity(dest), dest, quoted });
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
    for (const item of found.items) {
      if (!threads.has(item.key)) threads.set(item.key, { key: item.key, entries: [], now: new Map() });
      const t = threads.get(item.key), entry = { ...item, message: m.id, at: m.at, who: people[i], order: order++ };
      if (item.kind !== "link") {
        const before = t.now.get(entry.who.key);
        entry.change = !before ? "" : before.kind !== item.kind ? (item.kind === "outcome" ? "restored" : "") : before.words === item.words ? "repeated" : "updated";
        entry.alone = item.kind === "discarded" && !t.entries.some(e => e.kind === "outcome");
        t.now.set(entry.who.key, entry);
      }
      t.entries.push(entry);
    }
  });
  const results = [], links = [];
  for (const t of threads.values()) {
    const now = [...t.now.values()].sort((a, b) => b.order - a.order), kinds = new Set(now.map(e => e.kind));
    t.state = kinds.size > 1 ? "mixed" : now[0]?.kind || "link";
    // A link is shown as last labeled, with the writer of that label.
    t.now = now.length ? now : [t.entries.findLast(e => e.dest.label) || t.entries.at(-1)];
    t.last = now[0]?.order ?? t.entries.at(-1).order;
    (now.length ? results : links).push(t);
  }
  const rank = { outcome: 0, mixed: 1, discarded: 2, link: 3 };
  for (const list of [results, links]) list.sort((a, b) => rank[a.state] - rank[b.state] || b.last - a.last);
  scanned.clear();
  for (const [key, found] of kept) scanned.set(key, found);
  return { results, links, cut, messages: holding };
}

// ---------- the view inside Details ----------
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
  let scanned = new Map(), rows = new Map(), found = null, shown = null, tab = null, limit = PAGE, viewing = false, left = null, seen = [], names;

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
  function statement(e, key) {
    const item = node("div", null, "report-entry"), by = node("div", null, "report-by"), who = node("bdi", e.who.name, "report-who");
    item.dataset.kind = e.kind;
    const words = prose(e.kind === "link" ? e.dest.raw : e.text, naming);
    words.classList.add("report-text");
    item.append(words);
    if (e.dest?.url && e.dest.label) {
      const address = node("bdi", new URL(e.dest.url).href, "report-address");
      address.dir = "ltr";
      item.append(address);
    }
    by.append(node("span", KINDS[e.kind] + (e.change ? ", " + e.change : ""), "report-kind"), who);
    for (const tag of [e.who.tag, e.quoted && "in a quote"]) if (tag) by.append(node("span", tag, "report-tag"));
    by.append(said(e.at));
    if (e.message) {
      const b = button("See message", () => go({ room: shown, message: e.message }, key), "report-source");
      b.dataset.message = e.message;
      b.setAttribute("aria-label", "See the message from " + e.who.name + ", " + by.querySelector("time").textContent);
      by.append(b);
    } else by.append(node("span", "This message cannot be opened", "report-tag"));
    item.append(by);
    const hint = e.inert ? "An address here is only text. Tether does not open it."
      : e.dest?.address ? "Select the address to copy it. Tether does not open it." : "";
    if (hint) item.append(node("small", hint, "report-hint"));
    if (e.alone) item.append(node("small", "No earlier outcome for this is in the messages kept here.", "report-hint"));
    return item;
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
      place("thread " + t.key, JSON.stringify([t.state, t.entries.map(e => [e.kind, e.text, e.dest, e.quoted, e.change, e.alone, e.message, e.at, e.who])]), () => card(t));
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

  const tabs = [["results", "Results"], ["links", "Links"]].map(([id, label]) => {
    const b = button(label, () => {
      tab = id;
      limit = PAGE;
      update(true);
      ctx.panel(tab);
    });
    b.dataset.tab = id;
    return b;
  });
  el("reports-tabs").append(...tabs);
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
      r.messages.length >= KEPT && "A room keeps only its latest " + r.messages.length + " messages. Earlier results and links may be missing.",
      watch.gone && plural(watch.gone, "message") + " with results or links left the room's history since you opened this page.",
      found.cut && "A message here has more than " + MOST + " results and links. Open the message to see the rest."].filter(Boolean).join(" ");
  }
  function update(force) {
    const r = ctx.room(), next = [r.messages, r.agents, r.members, ctx.rooms(), ctx.online(), viewing];
    if (!force && next.every((item, i) => item === seen[i])) return;
    if (r.messages !== seen[0] || r.agents !== seen[1] || r.members !== seen[2] || !found) found = collect(r, scanned);
    seen = next;
    const { results, links } = found, aside = results.filter(t => t.state === "discarded").length;
    put(el("reports-count"), !results.length && !links.length ? "No results or links in the messages kept here."
      : plural(results.length, "reported result") + (aside ? " (" + aside + " discarded)" : "") + " and " + plural(links.length, "link") + ", taken from messages. Your own details stay above.");
    const note = notes(r);
    if (!viewing) return;
    tab ||= results.length || !links.length ? "results" : "links";
    const threads = found[tab], open = (r.status || "open") === "open";
    put(el("reports-title"), "From # " + r.title);
    put(el("reports-note"), note);
    el("reports-note").hidden = !note;
    for (const b of tabs) {
      put(b, (b.dataset.tab === "links" ? "Links " : "Results ") + found[b.dataset.tab].length);
      b.setAttribute("aria-pressed", String(b.dataset.tab === tab));
    }
    el("reports-empty").hidden = threads.length > 0;
    put(el("reports-empty"), tab === "links" ? (results.length ? "No other links. Links in results are listed under Results." : "No links in the messages kept here.")
      : "No results reported here." + (open ? " To report one, start a line in a message with “Work outcome:” or “Work discarded:”, then the result or its link." : ""));
    draw(threads);
  }
  function view(on) {
    viewing = on;
    box.hidden = !on;
    if (on) panel.dataset.view = "reports";
    else delete panel.dataset.view;
  }
  function clear() {
    view(false);
    opened.clear();
    rows.clear();
    list.replaceChildren();
    tab = null;
    limit = PAGE;
  }
  let before = 0; // where Details was
  function show(destination) {
    if (destination === "details") {
      view(false);
      return false;
    }
    if (destination) tab = destination;
    before = panel.scrollTop;
    view(true);
    update(true);
    panel.scrollTop = 0;
    el("reports-title").focus({ preventScroll: true });
    return true;
  }
  el("show-reports").onclick = () => {
    show();
    ctx.panel(tab);
  };
  function back() {
    if (!viewing) return false;
    view(false);
    ctx.panel("details");
    panel.scrollTop = before;
    el("show-reports").focus({ preventScroll: true });
    return true;
  }
  el("reports-back").onclick = back;

  return {
    back, show, panel: () => viewing ? tab : "details",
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
    // Details closed, or opened again after a message was looked at.
    close() { view(false); },
    resume() {
      const from = left;
      left = null;
      if (!from || from.room !== ctx.room()?.id || from.room !== shown) return false;
      ({ tab, limit } = from);
      view(true);
      update(true);
      panel.scrollTop = from.top;
      const item = rows.get("thread " + from.key)?.item;
      (item?.querySelector('[data-message="' + from.message + '"]') || el("reports-title")).focus({ preventScroll: true });
      return true;
    },
    forget(ids) { for (const id of lost.keys()) if (!ids.has(id)) lost.delete(id); },
  };
}
