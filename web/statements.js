// What each invited session says it is doing, from the owner's own snapshot.
// The words belong to the session. They are shown as plain text and never enter
// the plan, a prompt, a copy or the conversation. This page only reads them.
import { el, node, same } from "./dom.js?v=104";
import { KINDS } from "./invites.js?v=104";
import { said, shortId } from "./reports.js?v=104";
import { sender } from "./turns.js?v=104";

const MOST = 300;
const HIDDEN = /[\p{Cc}\p{Cs}\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]/u;
const UTC = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?\+00:00$/;
// The server promises one trimmed plain line. Anything else is not shown.
const readable = w => typeof w.text === "string" && !HIDDEN.test(w.text) && /[^\s\p{Cf}]/u.test(w.text) && !/^[^\S\ufeff]|[^\S\ufeff]$/.test(w.text)
  && [...w.text].length <= MOST && typeof w.at === "string" && UTC.test(w.at) && !Number.isNaN(Date.parse(w.at));

// { state, of }. of maps the id of each joined member to { state, text, at }.
export function statementsOf(r) {
  const list = r.member_intents, of = new Map();
  if (!Array.isArray(list)) return { state: list === undefined ? "unsupported" : "unreadable", of };
  // A row that names nobody could belong to anyone, so it proves no absence.
  const whole = list.every(w => typeof w?.member_id === "string");
  for (const m of r.members || []) {
    if (m.state !== "joined") continue;
    const own = list.filter(w => w?.member_id === m.id);
    of.set(m.id, !own.length && whole ? { state: "none" }
      : own.length === 1 && readable(own[0]) ? { state: "set", text: own[0].text, at: own[0].at } : { state: "unreadable" });
  }
  return { state: "known", of };
}

const put = (item, text) => { if (item.textContent !== text) item.textContent = text; };
// Add or remove the mark beside a name without touching the text around it.
export function mark(box, on) {
  const old = box.querySelector(".changed-mark");
  if (on && !old) box.append(node("span", "Changed", "changed-mark"));
  else if (!on) old?.remove();
}

// ctx: online(), open(room) when it is not closed or archived.
export function createStatements(ctx) {
  const box = el("work-statements"), list = el("statements-list");
  const rows = new Map(); // member id to its row, for the room shown
  let shown;

  // Names are used again after a session leaves. Its id then tells it apart.
  function about(r, m) {
    const twins = r.messages.map(sender).filter((s, i) => s.kind === "member" && s.id && s.id !== m.id && r.messages[i].author === m.name);
    return [(KINDS[m.kind] || "Session") + " session", twins.length && "ID " + shortId(m.id, twins.map(s => s.id))].filter(Boolean).join(", ");
  }
  function row(m) {
    const item = node("li", null, "statement"), head = node("div", null, "statement-head"), name = node("strong", m.name);
    const text = node("p", null, "statement-text"), kind = node("span"), by = node("small");
    item.dataset.member = m.id;
    text.dir = "auto";
    head.append(name, " ");
    by.append(kind);
    item.append(head, text, by);
    return { item, head, text, kind, by };
  }
  function note(r, state) {
    if (state === "unsupported") return "This server does not report what sessions say they are doing.";
    if (state === "unreadable") return "The statements could not be read.";
    return "Each session writes its own line. Tether shows it only to owners and leaves it out of messages and agent prompts."
      + (!ctx.online() ? " Offline. This is what this page last received."
        : !ctx.open(r) ? " Sessions cannot change it until you reopen the room." : "");
  }
  return {
    // changed: ids of members whose statement is new since the last look.
    render(r, changed) {
      const joined = (r.members || []).filter(m => m.state === "joined"), { state, of } = statementsOf(r);
      box.hidden = !joined.length;
      box.dataset.state = state;
      if (shown !== r.id) {
        rows.clear();
        list.replaceChildren();
        el("statements-help").open = false;
      }
      shown = r.id;
      put(el("statements-note"), note(r, state));
      const listed = state !== "known" ? [] : joined.filter(m => of.get(m.id).state !== "none" || changed.has(m.id));
      for (const [id, { item }] of rows) if (!listed.some(m => m.id === id)) {
        item.remove();
        rows.delete(id);
      }
      let at = list.firstChild;
      for (const m of listed) {
        const now = of.get(m.id), made = rows.get(m.id) || row(m), { item } = made;
        rows.set(m.id, made);
        if (item === at) at = at.nextSibling;
        else list.insertBefore(item, at);
        item.dataset.state = now.state === "none" ? "cleared" : now.state;
        put(made.text, now.text ?? (now.state === "none" ? "Cleared. It has no statement now." : "This statement could not be read."));
        put(made.kind, about(r, m));
        if (!same(made.at, now.at)) {
          made.by.querySelector("time")?.remove();
          if (now.at) made.by.append(said(now.at));
          made.at = now.at;
        }
        mark(made.head, changed.has(m.id));
      }
      const silent = state !== "known" ? [] : joined.filter(m => !listed.includes(m)).map(m => m.name);
      put(el("statements-none"), silent.length ? "No statement from " + silent.join(", ") + "." : "");
      el("statements-help").hidden = state !== "known" || !ctx.open(r);
    },
  };
}
