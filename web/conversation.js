// The conversation of the open room: grouped messages, day and New dividers,
// folding, previews of linked messages, the message menu, and where the reader
// is. A message already on screen is never rebuilt for unrelated news, so a
// selection, focus or an open fold survives. It shows messages. It never sends.
import { accent, portrait, tone } from "./identity.js?v=104";
import { button, el, node, same } from "./dom.js?v=104";
import { queueNotes } from "./queue.js?v=104";
import { copyText, isUuid, linkTo, roomLink } from "./links.js?v=104";
import { sessionMark } from "./members.js?v=104";
import { authorOf, body, messageLinks, preview as glance, roomAnchor, sender, splitQuote } from "./turns.js?v=104";

const LONG_CHARS = 1600, LONG_LINES = 20, GAP = 5 * 60000, NEAR = 64;

const date = m => new Date(m.at);
const valid = d => !Number.isNaN(d.getTime());
const clock = m => valid(date(m)) ? date(m).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }) : "";
const stamp = m => valid(date(m)) ? date(m).toLocaleString() : "";
function dayLabel(m) {
  const d = date(m), now = new Date(), before = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  if (!valid(d)) return "";
  if (d.toDateString() === now.toDateString()) return "Today";
  if (d.toDateString() === before.toDateString()) return "Yesterday";
  return d.toLocaleDateString([], { weekday: "short", day: "numeric", month: "long",
    ...(d.getFullYear() === now.getFullYear() ? {} : { year: "numeric" }) });
}
// tag says what kind of writer it is when that is not an agent of this room.
export function byline(m, r) {
  const { kind, id } = sender(m), self = kind === "owner", session = kind === "member";
  const agent = session ? null : r.agents.find(a => a.id === (self ? m.agent_id : id));
  if (session) {
    const member = r.members?.find(o => o.id === id);
    const agent = member && (member.icon || member.color) ? { ...member, provider: member.kind } : null;
    return { agent, session, label: m.author, tag: member ? "session" : "removed session" };
  }
  if (self && (m.recipient_id || m.recipient_ids?.length)) return { self, label: "You", tag: "" };
  return { agent, self, tag: self && m.author_kind && !m.agent_id ? "note" : "", label: self && agent ? "You → @" + agent.name
    : self && m.agent_id ? "You → removed agent" : !self && !agent ? m.author + " (removed)" : m.author };
}

// ctx: rooms(), fresh(room) for unread messages from others, watching(room)
// when the page and view are on screen, canReply(room), reply(message),
// canInvite(room) and invite(message) to let a session read from there,
// picked() for the messages in the reply draft and their numbers, usable(message)
// and collect(message) to put one in or take it out,
// files for the files of a message, open(target) to follow a link, caught()
// once the newest message is in view.
export function createConversation(ctx) {
  const history = el("history"), newer = el("new-messages"), newest = el("to-newest");
  const menu = el("turn-menu"), note = el("turn-note");
  const open = new Set(); // long messages shown in full
  const places = new Map(); // room id to where the reader was
  let rows = new Map(), room = null, fresh = [], divider = null, linked = null, wanted = null;
  let stick = true, away = true, emptyKey, active = null, lastTop = 0;

  const atBottom = () => history.scrollHeight - history.scrollTop - history.clientHeight < NEAR;
  // A resize or snapshot can beat the scroll event. Keep following through
  // layout changes only while the reader is still where we left them.
  const atNewest = () => history.clientHeight && history.scrollTop !== lastTop ? atBottom() : stick;
  const turns = () => [...history.querySelectorAll(".turn")];
  const find = id => id ? turns().find(t => t.dataset.message === id) : null;
  const offset = item => item.getBoundingClientRect().top - history.getBoundingClientRect().top;

  // The first message still in view, to hold its place while others change.
  function anchor() {
    const item = turns().find(t => offset(t) + t.offsetHeight > 0);
    return item && { item, id: item.dataset.message, top: offset(item) };
  }
  function remember() {
    if (!room || away || !history.clientHeight) return;
    lastTop = history.scrollTop;
    const at = stick ? null : anchor();
    places.set(room.id, at ? { id: at.id, top: at.top } : "end");
  }

  // ---------- one message ----------
  // Previews are looked up again on every update, so they follow a rename and
  // say so when a message is gone.
  function preview(to) {
    const r = ctx.rooms().find(item => item.id === to.room), m = r?.messages.find(item => item.id === to.message);
    return m ? { key: JSON.stringify([to, r.title, r.messages.length && m.at, m.author]), to, r, m } : { key: JSON.stringify([to, r?.title]), to, r };
  }
  function card({ to, r, m }, here) {
    const a = roomAnchor(to, "", "quote-card", ctx.open), head = node("span", null, "quote-head");
    const from = r && r.id !== here ? " in " + r.title : "";
    if (!m) {
      a.classList.add("gone");
      a.append(node("span", r ? "Linked message" + from + " is no longer in that room's history." : "This link points to a room that is not here."));
      return a;
    }
    const time = node("time", [dayLabel(m), clock(m)].filter(Boolean).join(", "));
    time.dateTime = m.at;
    head.append(node("strong", authorOf(m)), time);
    if (from) head.append(node("span", from.trim(), "quote-room"));
    a.append(head, node("span", glance(m) || "No text.", "quote-text"));
    a.setAttribute("aria-label", "Message from " + authorOf(m) + from + ". Open the original.");
    return a;
  }
  // A quote sent with a message, exactly as it went out.
  function sentQuote(q) {
    const to = { room: q.room, message: q.message }, a = roomAnchor(to, "", "quote-card sent", ctx.open), head = node("span", null, "quote-head");
    const time = node("time", clock(q));
    time.dateTime = q.at;
    head.append(node("strong", q.author), time);
    a.append(head, node("span", q.text, "quote-text"));
    a.setAttribute("aria-label", "Quoted message from " + q.author + ". Open the original.");
    return a;
  }
  const naming = {
    name(to) {
      const r = ctx.rooms().find(item => item.id === to.room);
      return r && (to.message ? "Message in " : "") + "# " + r.title;
    },
    open: to => ctx.open(to),
  };

  function fold(item, id) {
    const content = item.querySelector(".turn-body"), more = item.querySelector(".show-more");
    if (!more) return;
    const full = open.has(id);
    content.toggleAttribute("data-folded", !full);
    more.textContent = full ? "Show less" : "Show more";
    more.setAttribute("aria-expanded", String(full));
  }
  function build(m, key, r, joined, links) {
    const item = node("article", null, "turn"), { agent, self, session, label, tag } = byline(m, r);
    if (m.id) item.dataset.message = m.id;
    item.tabIndex = -1;
    item.classList.toggle("joined", joined);
    item.classList.toggle("mine", Boolean(self));
    const replyByAgent = !self && !session;
    if (agent && !self) {
      item.classList.add("agent-reply");
      accent(item, agent);
    }
    const by = node("div", null, "byline"), time = node("time", clock(m));
    time.dateTime = m.at;
    time.title = stamp(m);
    if (isUuid(r.id) && isUuid(m.id)) {
      const target = { room: r.id, message: m.id };
      const link = linkTo(node("a", time.textContent), target, () => ctx.open(target));
      link.title = "Link to this message";
      time.replaceChildren(link);
    }
    by.append(node("strong", label), ...(tag ? [node("span", tag, "turn-tag")] : []), time);
    const tools = node("div", null, "turn-tools");
    if (replyByAgent && m.text) {
      const direct = button("Copy message", () => copy(m.text, "Message copied", direct), "copy-message");
      direct.setAttribute("aria-label", "Copy message from " + authorOf(m));
      if (m.id) direct.tabIndex = -1;
      tools.append(direct);
    }
    if (m.id) {
      const reply = button("Reply", () => ctx.reply(m), "reply-turn");
      reply.setAttribute("aria-label", "Reply to this message from " + authorOf(m));
      reply.tabIndex = -1;
      const more = button("⋯", () => menu.hidden || active !== m.id ? openMenu(m, more) : closeMenu(true), "turn-more");
      more.setAttribute("aria-label", "Actions for the message from " + authorOf(m));
      more.setAttribute("aria-haspopup", "menu");
      more.title = "Copy, reply or add to a reply draft";
      more.tabIndex = -1;
      tools.append(reply, more);
    }
    const split = self ? splitQuote(m.text) : null, quote = split?.quote.room === room.id ? split.quote : null;
    const text = quote ? split.text : m.text;
    const content = node("div", null, "turn-body");
    if (quote) content.append(sentQuote(quote));
    content.append(...body(text, naming));
    item.append(session ? sessionMark(agent || m.author) : self || agent ? portrait(self ? null : agent) : node("span", "?", "portrait"));
    if (replyByAgent) {
      const head = node("div", null, "turn-head");
      head.append(by, tools);
      item.append(head);
    } else item.append(by, tools);
    // The order the server received it, which a reply shares with its message,
    // then where it is waiting. A row of its own, so a phone can wrap it.
    const meta = [...(m.turn ? [node("span", (self ? "Message #" : "Reply #") + m.turn, "turn-seq")] : []),
      ...(self ? queueNotes(m, r).map(text => node("span", text, "turn-tag turn-queue")) : [])];
    if (meta.length) {
      const line = node("div", null, "turn-meta");
      line.append(...meta);
      item.append(line);
    }
    item.append(content);
    const files = ctx.files?.list(m, r);
    // Several standalone image links can take screens of space on a phone.
    // Keep their original text in the fold and the controls outside it.
    const gallery = files?.querySelector(".file-gallery");
    if (text.length > LONG_CHARS || text.split("\n", LONG_LINES + 1).length > LONG_LINES
      || gallery?.childElementCount >= 4 && (text.length > 400 || text.split("\n", 7).length > 6)) {
      item.append(button("Show more", () => {
        const full = !open.has(key), top = offset(item);
        if (full) open.add(key);
        else open.delete(key);
        fold(item, key);
        // After folding, stay on the message instead of far below it.
        if (!full && top < 0) history.scrollTop += offset(item);
        settle();
      }, "show-more"));
      fold(item, key);
      // Tabbing to something hidden by the fold opens it.
      content.addEventListener("focusin", e => {
        if (open.has(key)) return;
        // Copying code that is in view leaves the message as it is.
        if (e.target.matches(".copy-code") && e.target.getBoundingClientRect().bottom <= content.getBoundingClientRect().bottom) return;
        open.add(key);
        fold(item, key);
      });
    }
    if (files) item.append(files);
    for (const p of links) item.append(card(p, room.id));
    item.oncontextmenu = e => {
      // Keep the browser's own menu for Shift, touch, links and selected text.
      if (!m.id || e.shiftKey || press.touch || press.selected || e.target.closest("a")) return;
      e.preventDefault();
      if (!press.selected) getSelection()?.removeAllRanges();
      openMenu(m, tools.querySelector(".turn-more"), e);
    };
    return item;
  }
  // What was true before the right button went down. Some systems select the
  // word under the pointer on the way to the menu.
  const press = { touch: false, selected: false };
  history.addEventListener("pointerdown", e => {
    const s = getSelection();
    press.touch = e.pointerType === "touch";
    press.selected = !!s && !s.isCollapsed && history.contains(s.anchorNode);
  });

  // ---------- the list ----------
  function plan(r) {
    const list = [];
    let last, day;
    r.messages.forEach((m, i) => {
      const today = date(m).toDateString(), label = dayLabel(m);
      if (today !== day && label) list.push({ key: "day " + today, sig: label, make: () => {
        const line = node("div", null, "day-divider");
        line.setAttribute("role", "separator");
        line.setAttribute("aria-label", label);
        line.append(node("span", label));
        return line;
      } });
      const starts = m.id && m.id === divider;
      if (starts) list.push({ key: "new", sig: "new", make: () => {
        const line = node("div", null, "new-divider");
        line.setAttribute("role", "separator");
        line.setAttribute("aria-label", "New messages");
        line.append(node("span", "New"));
        return line;
      } });
      const joined = !!last && !starts && today === day && same(sender(last), sender(m)) && last.author === m.author
        && last.agent_id === m.agent_id && last.turn === m.turn && last.recipient_id === m.recipient_id && same(last.recipient_ids, m.recipient_ids)
        && Math.abs(date(m) - date(last)) < GAP;
      const key = m.id || "at " + i, old = rows.get(key);
      const targets = old?.text === m.text ? old.targets : messageLinks((sender(m).kind === "owner" && splitQuote(m.text)?.text) || m.text);
      const links = targets.map(preview), named = old?.text === m.text ? old.named : /#room=/i.test(m.text);
      const { label: by, tag, agent } = byline(m, r);
      list.push({ key, text: m.text, targets, named,
        sig: JSON.stringify([by, tag, agent && [agent.icon, tone(agent)], m.at, joined, m.turn, queueNotes(m, r), links.map(p => p.key), named && titles(m.text), m.attachments, m.artifacts]),
        make: () => build(m, key, r, joined, links) });
      last = m;
      day = today;
    });
    return list;
  }
  // Titles shown by links in the text, so a rename redraws only those messages.
  function titles(text) {
    return (text.match(/#room=[0-9a-f-]{36}/gi) || []).slice(0, 100)
      .map(hit => ctx.rooms().find(r => r.id === hit.slice(6).toLowerCase())?.title || "").join("\n");
  }
  let colors;
  function reconcile(r) {
    const next = new Map(), focus = document.activeElement;
    const agents = new Map(r.agents.map(a => [a.name.toLowerCase(), a]));
    for (const m of r.members || []) {
      if (m.state === "joined" && (m.icon || m.color)) agents.set(m.name.toLowerCase(), { ...m, provider: m.kind });
    }
    const palette = JSON.stringify([...agents.values()].map(a => [a.name, tone(a)]));
    let at = history.firstChild;
    for (const row of plan(r)) {
      const old = rows.get(row.key);
      if (old && old.sig === row.sig && old.text === row.text) row.item = old.item;
      else {
        row.item = row.make();
        if (old?.item.contains(focus)) row.refocus = [...old.item.querySelectorAll("a,button")].indexOf(focus);
        if (old) {
          if (at === old.item) at = at.nextSibling;
          old.item.remove();
        }
      }
      // A mention names the current agent. Recolor it in place without
      // replacing selected text or moving focus when another agent changes.
      if (row.item !== old?.item || colors !== palette) {
        for (const tag of row.item.querySelectorAll(".mention")) {
          const mentioned = agents.get(tag.textContent.slice(1).toLowerCase());
          tag.style.color = mentioned ? tone(mentioned) : "";
        }
      }
      if (row.item === at) at = at.nextSibling;
      else history.insertBefore(row.item, at);
      if (row.refocus !== undefined) (row.item.querySelectorAll("a,button")[row.refocus] || row.item).focus({ preventScroll: true });
      delete row.make;
      next.set(row.key, row);
    }
    while (at) {
      const gone = at;
      at = at.nextSibling;
      gone.remove();
    }
    rows = next;
    colors = palette;
    for (const id of open) if (!rows.has(id)) open.delete(id);
    if (active && !rows.has(active)) closeMenu();
    mark();
    rove();
  }
  function mark() {
    for (const t of turns()) {
      const on = !!linked && t.dataset.message === linked;
      t.classList.toggle("linked", on);
      if (on) t.setAttribute("aria-current", "true");
      else t.removeAttribute("aria-current");
    }
    number();
  }
  // Which messages are in the reply draft of this room.
  function number() {
    const picked = ctx.picked();
    for (const t of turns()) {
      const n = picked.get(t.dataset.message), old = t.querySelector(".reply-mark");
      if (!n) {
        delete t.dataset.reply;
        old?.remove();
      } else if (t.dataset.reply !== String(n)) {
        t.dataset.reply = n;
        const line = old || t.appendChild(node("div", null, "reply-mark"));
        line.textContent = "Number " + n + " in your reply draft";
      }
    }
  }

  function toBottom() {
    history.scrollTop = history.scrollHeight;
    stick = true;
    settle();
  }
  // Bring a message fully into view, or its start when it is taller.
  function reach(item) {
    const space = history.clientHeight - item.offsetHeight;
    history.scrollTop += offset(item) - (space > 0 ? Math.min(space / 2, 160) : 0);
  }
  // Counts and jump buttons for where the reader is now.
  function settle() {
    if (history.clientHeight && history.firstChild) stick = atBottom();
    pills();
    remember();
  }
  function pills() {
    const n = stick ? 0 : fresh.length;
    newer.hidden = !n;
    if (n) newer.textContent = (n > 99 ? "99+" : n) + (n === 1 ? " new message ↓" : " new messages ↓");
    newest.hidden = stick || !!n || !room?.messages.length
      || history.scrollHeight - history.scrollTop - history.clientHeight < history.clientHeight;
  }

  function show(id) {
    const item = find(id);
    if (!item || !history.clientHeight) return false;
    // Jump straight to the previews when the message lists many image URLs.
    if (!item.querySelector(".file-gallery")) open.add(id);
    fold(item, id);
    linked = id;
    mark();
    reach(item);
    item.classList.remove("flash");
    void item.offsetWidth;
    item.classList.add("flash");
    item.focus({ preventScroll: true });
    stick = atBottom();
    settle();
    return true;
  }

  // blank(): draws the introduction of a room without messages.
  function draw(r, blank, blankKey) {
    const changed = room?.id !== r.id, opening = changed || away;
    if (changed) {
      closeMenu();
      divider = linked = null;
      rows = new Map();
      emptyKey = undefined;
      history.replaceChildren();
      history.dataset.room = r.id;
      stick = true;
    } else if (away) divider = null;
    else stick = atNewest();
    room = r;
    away = false;
    fresh = ctx.fresh(r);
    // New starts at the first unread message. It stays there once it is read.
    if (fresh.length && (opening || !stick || !ctx.watching(r))) divider = fresh[0].id;
    if (!r.messages.length) {
      if (emptyKey !== blankKey || rows.size) {
        rows = new Map();
        emptyKey = blankKey;
        blank(history);
      }
      stick = true;
      pills();
      return;
    }
    if (emptyKey !== undefined) {
      history.replaceChildren();
      emptyKey = undefined;
    }
    const hold = !opening && !stick && history.clientHeight ? anchor() : null, held = [...turns()].map(t => [t, t.dataset.message]);
    const top = hold?.top;
    reconcile(r);
    const place = places.get(r.id);
    if (opening) {
      const item = place && place !== "end" ? find(place.id) : null;
      if (item) history.scrollTop += offset(item) - place.top;
      else if (divider) land();
      else history.scrollTop = history.scrollHeight;
    } else if (stick) history.scrollTop = history.scrollHeight;
    else if (hold) {
      // When the held message was trimmed, the next one that is left keeps its place.
      const same = hold.item.isConnected ? hold.item : find(hold.id)
        || held.slice(held.findIndex(([t]) => t === hold.item)).map(([, id]) => find(id)).find(Boolean);
      if (same) history.scrollTop += offset(same) - top;
    }
    const jump = wanted?.room === r.id ? wanted.message : null;
    wanted = null;
    if (!jump || !show(jump)) settle();
  }
  // Start reading at New. When the rest fits, this ends at the newest message.
  function land() {
    const line = history.querySelector(".new-divider");
    if (line) history.scrollTop += offset(line) - 8;
  }

  function track(resized) {
    if (!history.clientHeight || !room) return;
    const before = stick;
    stick = atNewest();
    if (resized && stick) history.scrollTop = history.scrollHeight;
    pills();
    remember();
    if (stick && (!before || fresh.length)) ctx.caught();
  }
  history.addEventListener("scroll", () => track(false), { passive: true });
  if (window.ResizeObserver) new ResizeObserver(() => track(true)).observe(history);
  newer.onclick = newest.onclick = () => {
    toBottom();
    ctx.caught();
    history.focus({ preventScroll: true });
  };

  // ---------- message menu ----------
  // One tab stop for all messages. The arrow keys move between them.
  let stop;
  function rove(item) {
    const list = [...history.querySelectorAll(".turn-more")];
    if (item) stop = item;
    if (!list.includes(stop)) stop = list.at(-1);
    for (const b of list) b.tabIndex = b === stop ? 0 : -1;
  }
  history.addEventListener("focusin", e => {
    const more = e.target.closest(".turn")?.querySelector(".turn-more");
    if (more) rove(more);
  });
  history.addEventListener("keydown", e => {
    if (e.isComposing || !e.target.matches(".turn,.turn-tools button")) return;
    const list = turns(), i = list.indexOf(e.target.closest(".turn"));
    const next = { ArrowUp: list[i - 1], ArrowDown: list[i + 1], Home: list[0], End: list.at(-1) }[e.key];
    if (next) {
      e.preventDefault();
      next.querySelector(".turn-more")?.focus();
    } else if (["ArrowLeft", "ArrowRight"].includes(e.key) && e.target.matches("button")) {
      const buttons = [...e.target.parentElement.children].filter(b => b.offsetWidth);
      const other = buttons[buttons.indexOf(e.target) + (e.key === "ArrowLeft" ? -1 : 1)];
      if (!other) return;
      e.preventDefault();
      other.focus();
    }
  });
  let opener;
  function openMenu(m, from, point) {
    closeMenu();
    active = m.id;
    opener = from;
    from.setAttribute("aria-expanded", "true");
    const act = (id, label, run) => {
      const b = button(label, () => {
        closeMenu(!["reply", "invite"].includes(id));
        run();
      });
      b.dataset.act = id;
      b.setAttribute("role", "menuitem");
      b.tabIndex = -1;
      return b;
    };
    const items = [act("link", "Copy link", () => copy(roomLink(room.id, m.id), "Link copied")),
      ...(m.text ? [act("text", "Copy text", () => copy(m.text, "Text copied"))] : []),
      ...(ctx.usable(m) ? [act("collect", ctx.picked().has(m.id) ? "Remove from reply draft" : "Add to reply draft", () => ctx.collect(m))] : [])];
    if (ctx.canReply(room)) items.push(act("reply", "Reply", () => ctx.reply(m)));
    if (ctx.files?.canAttach(room.id, m.id)) items.push(act("artifacts", "Attach matching files", () => ctx.files.attach(room.id, m.id)));
    if (ctx.canInvite(room)) items.push(act("invite", "Invite a session from here", () => ctx.invite(m)));
    const head = node("div", [authorOf(m), stamp(m)].filter(Boolean).join(" · "), "menu-head");
    head.setAttribute("aria-hidden", "true");
    menu.replaceChildren(head, ...items);
    menu.hidden = false;
    const box = from.getBoundingClientRect(), x = point ? point.clientX : box.right - menu.offsetWidth, y = point ? point.clientY : box.bottom + 4;
    menu.style.left = Math.max(8, Math.min(x, innerWidth - menu.offsetWidth - 8)) + "px";
    menu.style.top = Math.max(8, Math.min(y, innerHeight - menu.offsetHeight - 8)) + "px";
    items[0].focus({ preventScroll: true });
  }
  function closeMenu(restore) {
    if (menu.hidden) return;
    menu.hidden = true;
    menu.replaceChildren();
    active = null;
    opener?.removeAttribute("aria-expanded");
    if (restore && opener?.isConnected) opener.focus({ preventScroll: true });
  }
  menu.addEventListener("keydown", e => {
    const items = [...menu.querySelectorAll("button")], i = items.indexOf(document.activeElement);
    if (e.key === "Escape" || e.key === "Tab") {
      e.preventDefault();
      e.stopPropagation();
      return closeMenu(true);
    }
    const next = { ArrowDown: items[(i + 1) % items.length], ArrowUp: items.at(i - 1), Home: items[0], End: items.at(-1) }[e.key];
    if (!next) return;
    e.preventDefault();
    next.focus();
  });
  menu.addEventListener("contextmenu", e => e.preventDefault());
  document.addEventListener("pointerdown", e => {
    if (!menu.contains(e.target) && !opener?.contains(e.target)) closeMenu();
  });
  addEventListener("resize", () => closeMenu());
  history.addEventListener("wheel", () => closeMenu(), { passive: true });

  let timer;
  async function copy(text, done, from = opener) {
    const ok = await copyText(text);
    clearTimeout(timer);
    note.replaceChildren(node("span", ok ? done : "This browser did not allow copying. Copy it here:"));
    note.hidden = false;
    if (ok) {
      timer = setTimeout(() => { note.hidden = true; }, 2200);
      return;
    }
    const field = node("textarea");
    field.readOnly = true;
    field.rows = 1;
    field.value = text;
    field.setAttribute("aria-label", "Text to copy");
    note.append(field, button("Close", () => {
      note.hidden = true;
      from?.focus?.({ preventScroll: true });
    }));
    field.focus();
    field.select();
  }

  return {
    draw, show, toBottom, atNewest,
    // Show this message once its room is drawn.
    want(target) { wanted = target; },
    unmark() {
      wanted = null;
      if (linked) { linked = null; mark(); }
    },
    // The reply draft changed. The marks take room, so the reader stays in place.
    picks() {
      stick = atNewest();
      const hold = stick ? null : anchor();
      number();
      if (stick) history.scrollTop = history.scrollHeight;
      else if (hold) history.scrollTop += offset(hold.item) - hold.top;
      settle();
    },
    // After reading: the counts follow at once.
    read() {
      fresh = [];
      pills();
    },
    leave() {
      // Read the old position before a new draft resizes the phone composer.
      // A quick switch can beat the browser's last scroll event.
      if (!away && room && history.clientHeight) {
        stick = atNewest();
        remember();
      }
      away = true;
      closeMenu();
    },
    clear() {
      closeMenu();
      history.replaceChildren();
      rows = new Map();
      room = null;
      emptyKey = undefined;
      newer.hidden = newest.hidden = true;
    },
    forget(ids) { for (const id of places.keys()) if (!ids.has(id)) places.delete(id); },
    own() {
      divider = null;
      toBottom();
    },
  };
}
