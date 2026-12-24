// The terminals of one room: tabs, minimize, size and sharing. Tabs come from
// the room (shared sessions, progress, pins) and from sessions opened here.
// Closing or minimizing only stops viewing. Nothing here ends or renames a
// session, and opening one is always an explicit choice.
import { button, el, node, options } from "./dom.js?v=56";

const TABS = "tether-dock-tabs", SIZE = "tether-dock-size";
const pairName = t => t.session + " on " + t.machine;
const samePair = (a, b) => !!a && !!b && a.machine === b.machine && a.session === b.session;
const keyOf = t => JSON.stringify([t.progress ? "progress" : t.agent ? "pin" : t.shared ? "shared" : "open",
  t.agent || "", t.machine, t.session]);
const sameTab = (a, b) => !!a && !!b && keyOf(a) === keyOf(b);

export const sharedTab = ({ machine, session }) => ({ machine, session, shared: true, label: "Shared with this room" });
export function agentTab(a, progress) {
  return {
    agent: a.id, name: a.name, machine: a.machine, session: progress ? a.session : a.terminal, progress: !!progress,
    label: progress ? "@" + a.name + " progress" : "Pinned for @" + a.name,
  };
}

function stored(area, key) {
  try { return JSON.parse(window[area].getItem(key)) || {}; } catch { return {}; }
}
function store(area, key, value) {
  try { window[area].setItem(key, JSON.stringify(value)); } catch {}
}

// ctx: terms, room(), machines(), sessions(machine) as open independent ones,
// isProgress(machine, session), online(), locked(), supports(name), isOpen(room),
// viewing() while Rooms is shown, share(machine, session), request(type, data),
// manage(tab) to continue in Terminals, opening() before the dock shows and
// changed() when the conversation comes back into view.
export function createDock(ctx) {
  const { terms } = ctx;
  const dock = el("room-terminals"), tabs = el("room-terminal-tabs"), closes = el("room-terminal-closes");
  const picker = el("room-session"), grip = el("dock-resize"), offerBox = el("dock-offer"), dialog = el("share-dialog");
  // Per room, for this browser tab: sessions opened here and tabs closed here.
  const memory = new Map();
  for (const [id, saved] of Object.entries(stored("sessionStorage", TABS))) {
    const pairs = Array.isArray(saved?.extra) ? saved.extra : [], keys = Array.isArray(saved?.closed) ? saved.closed : [];
    memory.set(id, {
      extra: pairs.filter(t => typeof t?.machine === "string" && typeof t.session === "string")
        .map(({ machine, session }) => ({ machine, session })),
      closed: new Set(keys.filter(k => typeof k === "string")),
    });
  }
  let shownRoom = null, attached = null, resting = null, cursor = null, drawn, notice = "", offer = null, asking = null;

  function mine(id = ctx.room()?.id) {
    if (!memory.has(id)) memory.set(id, { extra: [], closed: new Set() });
    return memory.get(id);
  }
  function save() {
    store("sessionStorage", TABS, Object.fromEntries([...memory].filter(([, m]) => m.extra.length || m.closed.size)
      .map(([id, m]) => [id, { extra: m.extra, closed: [...m.closed] }])));
  }
  const host = name => ctx.machines().find(m => m.name === name);
  function listed(t) {
    const m = host(t.machine);
    return !!m && !m.error && (t.progress || !ctx.isProgress(t.machine, t.session))
      && m.sessions.some(s => s.name === t.session && !s.exited);
  }
  // Every tab the room can offer, including the ones closed here.
  function all(r) {
    const items = (r.terminals || []).map(sharedTab);
    for (const a of r.agents) {
      if (a.session) items.push(agentTab(a, true));
      if (a.terminal) items.push(agentTab(a, false));
    }
    return items.concat(mine(r.id).extra.filter(t => !items.some(i => i.shared && samePair(i, t))));
  }
  // Drop what a fresh snapshot rules out. An outage rules out nothing.
  function prune(r) {
    const m = mine(r.id), extra = m.extra.filter(t => {
      const h = host(t.machine);
      return !h?.reported || h.error || listed(t);
    }).filter(t => !r.terminals?.some(s => samePair(s, t)));
    const known = new Set(all(r).map(keyOf)), closed = [...m.closed].filter(k => known.has(k));
    if (extra.length === m.extra.length && closed.length === m.closed.size) return;
    m.extra = extra;
    m.closed = new Set(closed);
    save();
  }

  // ---------- attach, detach, close ----------
  function detach(message = "") {
    if (attached) terms.close();
    attached = null;
    notice = message;
  }
  function leave() {
    if (dock.hidden) return;
    detach();
    shownRoom = resting = offer = cursor = drawn = null;
    if (dialog.open) dialog.close();
    el("toggle-agents").setAttribute("aria-expanded", "false");
    dock.hidden = true;
    delete dock.dataset.min;
    header();
    tabs.replaceChildren();
    closes.replaceChildren();
    picker.replaceChildren();
    actions();
  }
  // Header buttons follow the dock. A minimized one offers Terminals again.
  function header() {
    const open = !dock.hidden && !minimized();
    el("return-room").hidden = !open;
    el("show-terminals").hidden = open;
  }
  const minimized = () => "min" in dock.dataset;
  function open(tab, { fresh } = {}) {
    const r = ctx.room();
    if (!ctx.isOpen(r) || !ctx.viewing()) return false;
    if (tab && terms.changing(tab.machine, tab.session)) return false;
    ctx.opening();
    shownRoom = r.id;
    dock.hidden = false;
    delete dock.dataset.min;
    resting = null;
    header();
    notice = "";
    // A session the room already shares has its own tab.
    if (tab && !tab.agent && !tab.shared && r.terminals?.some(t => samePair(t, tab))) tab = sharedTab(tab);
    if (tab) {
      const m = mine();
      if (!tab.agent && !tab.shared && !m.extra.some(t => samePair(t, tab))) m.extra.push({ machine: tab.machine, session: tab.session });
      m.closed.delete(keyOf(tab));
      save();
      cursor = keyOf(tab);
    }
    const going = tab && sameTab(tab, attached) && terms.live();
    if (attached && !tab) terms.close();
    attached = tab || null;
    offer = tab && fresh ? tab : samePair(offer, tab) ? offer : null;
    draw(r);
    if (attached && !going) {
      terms.open(tab.machine, tab.session, null, {
        label: tab.agent && !tab.progress ? "@" + tab.name + " pin" : tab.label || "Independent",
        progress: tab.progress, detach: release,
      });
    }
    size();
    const at = tabs.querySelector("[aria-selected=true]") || tabs.querySelector("[aria-disabled=false]")
      || (picker.disabled ? el("return-room") : picker);
    at.focus({ preventScroll: true });
    at.scrollIntoView({ block: "nearest", inline: "nearest" });
    return true;
  }
  // Detach stops viewing. The tab stays until it is closed.
  function release(message = "Detached. The session keeps running. Choose a terminal to view it again.") {
    detach(message);
    draw(ctx.room());
    focusTab();
  }
  function focusTab() {
    const at = [...tabs.children].find(b => b.dataset.key === cursor) || tabs.firstElementChild
      || (picker.disabled ? el("return-room") : picker);
    at.focus({ preventScroll: true });
    at.scrollIntoView({ block: "nearest", inline: "nearest" });
  }
  function close(t) {
    const r = ctx.room(), m = mine(), key = keyOf(t), index = [...tabs.children].findIndex(b => b.dataset.key === key);
    if (sameTab(t, attached)) detach("Tab closed. The session keeps running.");
    if (samePair(offer, t)) offer = null;
    if (t.agent || t.shared) m.closed.add(key);
    else m.extra = m.extra.filter(o => !samePair(o, t));
    save();
    cursor = tabs.children[index + 1]?.dataset.key || tabs.children[index - 1]?.dataset.key || null;
    draw(r);
    focusTab();
  }
  function minimize() {
    resting = attached;
    detach();
    dock.dataset.min = "";
    header();
    ctx.changed();
    el("dock-restore").focus({ preventScroll: true });
  }
  function restore() {
    const tab = resting && all(ctx.room()).find(t => sameTab(t, resting));
    if (tab && ctx.online() && listed(tab)) return open(tab);
    const gone = resting;
    open();
    if (!gone) return;
    notice = pairName(gone) + " is not available now. Choose a terminal.";
    draw(ctx.room());
  }

  tabs.addEventListener("keydown", e => {
    const list = [...tabs.children], at = list.indexOf(e.target);
    if (at < 0 || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === "Delete") {
      e.preventDefault();
      closes.children[at].click();
      return;
    }
    const next = { ArrowRight: (at + 1) % list.length, ArrowLeft: (at + list.length - 1) % list.length, Home: 0, End: list.length - 1 }[e.key];
    if (next === undefined) return;
    e.preventDefault();
    // Moving never attaches. Enter or Space opens the focused tab.
    cursor = list[next].dataset.key;
    for (const b of list) b.tabIndex = b.dataset.key === cursor ? 0 : -1;
    list[next].focus({ preventScroll: true });
    list[next].scrollIntoView({ block: "nearest", inline: "nearest" });
  });

  // ---------- sharing ----------
  const linkOn = machine => ctx.room()?.terminals?.find(t => t.machine === machine);
  const canShare = machine => ctx.supports(linkOn(machine) ? "room_terminal_replace" : "room_terminal_link");
  // Keep a session with the room. Replacing another one asks first.
  function keep(pair) {
    if (ctx.locked()) return;
    const linked = linkOn(pair.machine);
    if (!linked) return ctx.share(pair.machine, pair.session);
    if (samePair(linked, pair)) return;
    ask({ expect: linked, pair, title: "Replace the shared session?", act: "Replace",
      text: "This room shares " + pairName(linked) + ". Share " + pairName(pair) + " instead, for everyone in this room? "
        + "This only changes the link.",
      run: () => ctx.share(pair.machine, pair.session) });
  }
  function unshare(pair) {
    if (ctx.locked()) return;
    const room_id = ctx.room().id;
    ask({ expect: pair, title: "Stop sharing this session?", act: "Stop sharing",
      text: pairName(pair) + " leaves this room for everyone. The session keeps running, and agent pins stay.",
      run: () => ctx.request("room_terminal_unlink", { room_id, machine: pair.machine, session: pair.session }) });
  }
  function ask(question) {
    asking = { ...question, room: ctx.room().id };
    el("share-title").textContent = question.title;
    el("share-text").textContent = question.text;
    el("share-confirm").textContent = question.act;
    dialog.showModal();
    check();
    el("share-cancel").focus();
  }
  // The answer only counts for the link that was shown.
  function check() {
    if (!dialog.open) return;
    const r = ctx.room();
    if (r?.id !== asking.room || !ctx.isOpen(r) || (ctx.online() && !samePair(linkOn(asking.expect.machine), asking.expect))) return dialog.close();
    const gone = asking.pair && !listed(asking.pair);
    el("share-confirm").disabled = ctx.locked() || gone;
    el("share-note").textContent = !ctx.online() ? "Offline. Nothing was changed." : gone ? pairName(asking.pair) + " is not available now." : "";
  }
  el("share-confirm").onclick = () => {
    check();
    if (!dialog.open || el("share-confirm").disabled) return;
    const { run } = asking;
    dialog.close();
    run();
  };
  el("share-cancel").onclick = () => dialog.close();

  // Buttons for the open terminal that belong to the room.
  function actions() {
    const share = el("term-share"), stop = el("term-unshare");
    el("term-manager").hidden = !attached;
    share.hidden = !attached || attached.agent || attached.shared || !canShare(attached.machine);
    stop.hidden = !attached?.shared || !ctx.supports("room_terminal_unlink");
    share.disabled = stop.disabled = ctx.locked();
    if (!share.hidden) share.textContent = linkOn(attached.machine) ? "Share instead of " + linkOn(attached.machine).session : "Share with this room";
    const on = !!offer && samePair(offer, attached) && !share.hidden;
    offerBox.hidden = !on;
    if (!on) return;
    const linked = linkOn(offer.machine);
    el("offer-text").textContent = linked
      ? "This room already shares " + pairName(linked) + ". Keep that, or share " + offer.session + " instead?"
      : "Keep " + pairName(offer) + " with this room, so it is here for every browser?";
    el("offer-keep").textContent = linked ? "Replace…" : "Keep in room";
    el("offer-keep").disabled = ctx.locked();
  }
  const closeMore = () => { el("term-more").open = false; };
  el("offer-keep").onclick = () => keep(offer);
  el("offer-dismiss").onclick = () => {
    offer = null;
    actions();
    focusTab();
  };
  el("term-share").onclick = () => { closeMore(); keep(attached); };
  el("term-unshare").onclick = () => { closeMore(); unshare(attached); };
  el("term-manager").onclick = () => { closeMore(); ctx.manage(attached); };
  el("dock-minimize").onclick = minimize;
  el("dock-restore").onclick = restore;
  el("dock-close").onclick = () => {
    leave();
    ctx.changed();
    el("show-terminals").focus({ preventScroll: true });
  };

  // ---------- size ----------
  // Beside the conversation it sets the width, above it the height. Percent,
  // so it follows the window. Phones show one or the other.
  const stacked = matchMedia("(max-width: 1100px)"), narrow = matchMedia("(max-width: 720px)");
  const sizes = stored("localStorage", SIZE);
  function limits() {
    const box = dock.parentElement.getBoundingClientRect(), high = stacked.matches;
    const total = (high ? box.height : box.width) || 1, least = high ? 200 : 340, rest = high ? 220 : 340;
    const min = Math.round(least / total * 100), max = Math.round(100 - rest / total * 100);
    return min < max ? { min, max } : { min: 50, max: 50 };
  }
  function size(next) {
    if (dock.hidden || minimized() || narrow.matches) return;
    const side = stacked.matches ? "height" : "width", { min, max } = limits();
    if (next !== undefined) {
      sizes[side] = Math.min(max, Math.max(min, next));
      store("localStorage", SIZE, sizes);
    }
    const wish = Number.isFinite(sizes[side]) ? sizes[side] : side === "height" ? 49 : 55;
    const now = Math.round(Math.min(max, Math.max(min, wish)));
    dock.style.setProperty("--dock-size", now + "%");
    grip.setAttribute("aria-orientation", side === "height" ? "horizontal" : "vertical");
    for (const [name, value] of [["min", min], ["max", max], ["now", now]]) grip.setAttribute("aria-value" + name, value);
    grip.setAttribute("aria-valuetext", now + "% of the room");
    return now;
  }
  new ResizeObserver(() => size()).observe(dock.parentElement);
  stacked.addEventListener("change", () => size());
  let drag = null;
  grip.onpointerdown = e => {
    if (e.button) return;
    e.preventDefault();
    grip.focus({ preventScroll: true });
    grip.setPointerCapture(e.pointerId);
    drag = { id: e.pointerId };
  };
  grip.onpointermove = e => {
    if (drag?.id !== e.pointerId) return;
    const box = dock.parentElement.getBoundingClientRect();
    // The dock sits on the right, or on top.
    size(stacked.matches ? (e.clientY - box.top) / box.height * 100 : (box.right - e.clientX) / box.width * 100);
  };
  grip.onpointerup = grip.onpointercancel = grip.onlostpointercapture = () => { drag = null; };
  grip.onkeydown = e => {
    const now = Number(grip.getAttribute("aria-valuenow")), step = e.shiftKey ? 10 : 2;
    const grow = stacked.matches ? "ArrowDown" : "ArrowLeft", shrink = stacked.matches ? "ArrowUp" : "ArrowRight";
    const next = { [grow]: now + step, [shrink]: now - step, Home: 0, End: 100 }[e.key];
    if (next === undefined) return;
    e.preventDefault();
    size(next);
  };

  // ---------- draw ----------
  // Why the attached tab can no longer be shown, or an empty string.
  function lost(r, items) {
    const t = attached, agent = r.agents.find(a => a.id === t.agent);
    if (!host(t.machine) || (t.progress && agent?.state === "offline")) return t.machine + " went offline. Reconnect it or choose another terminal.";
    if (t.progress && (agent?.session !== t.session || !listed(t))) return "Progress ended. Check the conversation for the result.";
    if (t.shared && !items.some(i => sameTab(i, t))) {
      const now = linkOn(t.machine);
      return now ? "The shared session changed. This room now shares " + pairName(now) + "."
        : pairName(t) + " is no longer shared with this room.";
    }
    if (t.agent && !items.some(i => sameTab(i, t))) return "The pin changed. Choose a terminal.";
    return listed(t) ? "" : t.session + " became unavailable on " + t.machine + ".";
  }
  function draw(r) {
    check();
    if (dock.hidden) return;
    if (!ctx.viewing() || shownRoom !== r?.id || !ctx.isOpen(r)) return leave();
    prune(r);
    // Sharing the open session changes its tab, not its connection.
    if (attached && !attached.agent && !attached.shared && r.terminals?.some(t => samePair(t, attached))) {
      attached = sharedTab(attached);
      cursor = keyOf(attached);
      offer = null;
      terms.label(attached.label);
    }
    const every = all(r), closed = mine(r.id).closed;
    if (ctx.online() && attached) {
      const reason = lost(r, every);
      if (reason) detach(reason);
    }
    actions();
    const items = every.filter(t => !closed.has(keyOf(t))), hidden = every.filter(t => closed.has(keyOf(t)));
    const spare = ctx.machines().flatMap(m => ctx.sessions(m.name)
      .map(session => ({ machine: m.name, session })).filter(s => !every.some(t => samePair(t, s))));
    const ready = items.map(t => ctx.online() && listed(t)), back = hidden.filter(t => ctx.online() && listed(t));
    // An unrelated room message must not reset keyboard focus or a native picker.
    const key = JSON.stringify([items, ready, attached, resting, spare, back, ctx.online(), !!ctx.machines().length, notice, minimized()]);
    if (key === drawn) return;
    drawn = key;
    el("dock-title").textContent = minimized() ? resting ? "Minimized: " + pairName(resting) : "Terminals minimized" : "Terminals";
    const choices = [...spare.map(t => [t, pairName(t)]), ...back.map(t => [t, "Closed tab: " + (t.agent ? t.label + " · " : "Shared · ") + pairName(t)])];
    options(picker, [["", choices.length ? "Open a session" : "No other sessions"], ...choices.map(([, text], i) => [String(i), text])], "");
    picker.disabled = !ctx.online() || !choices.length;
    picker.onchange = () => {
      const choice = choices[picker.value]?.[0];
      picker.value = "";
      if (choice) open(choice);
    };
    const held = tabs.contains(document.activeElement);
    if (!items.some(t => keyOf(t) === cursor)) cursor = attached && items.some(t => sameTab(t, attached)) ? keyOf(attached) : items[0] ? keyOf(items[0]) : null;
    tabs.replaceChildren(...items.map((t, i) => {
      const b = button("", () => {
        cursor = keyOf(t);
        if (ctx.online() && listed(t)) return open(t);
        if (attached) return;
        notice = pairName(t) + (ctx.online() ? " is not available now." : " opens again once Tether is connected.");
        draw(ctx.room());
        focusTab();
      });
      const on = sameTab(t, attached);
      b.dataset.key = keyOf(t);
      b.setAttribute("role", "tab");
      b.setAttribute("aria-selected", String(on));
      b.setAttribute("aria-disabled", String(!ready[i]));
      if (on) b.setAttribute("aria-controls", "term-open");
      b.setAttribute("aria-keyshortcuts", "Delete");
      b.tabIndex = keyOf(t) === cursor ? 0 : -1;
      b.style.gridColumn = i + 1;
      const title = t.agent ? "@" + t.name + (t.progress ? "" : " · Pin") : t.session;
      const detail = !ready[i] ? "Offline" : t.progress ? "Progress" : t.agent ? t.session : t.shared ? "Shared" : "";
      b.append(node("span", title), node("small", [detail, t.machine].filter(Boolean).join(" · ")));
      b.title = [t.label, t.session, t.machine].filter(Boolean).join(" · ");
      b.setAttribute("aria-label", b.title + (ready[i] ? "" : ", offline"));
      return b;
    }));
    closes.replaceChildren(...items.map((t, i) => {
      const b = button("×", () => close(t));
      b.tabIndex = -1; // Delete on the tab does the same
      b.title = "Close tab. The session keeps running.";
      b.setAttribute("aria-label", "Close tab " + [t.label, t.session, t.machine].filter(Boolean).join(" · "));
      b.style.gridColumn = i + 1;
      return b;
    }));
    if (held && tabs.childElementCount) [...tabs.children].find(b => b.dataset.key === cursor)?.focus({ preventScroll: true });
    el("room-terminal-empty").textContent = !ctx.online() ? "Waiting for Tether. Your draft stays in this tab."
      : notice || (!ctx.machines().length ? "No computers connected. Connect one under Machines."
      : ready.some(Boolean) ? "Choose a terminal to view it here. Typing starts off."
      : choices.length ? "Choose Open a session to view one here. Typing starts off."
      : "No live sessions. Choose New terminal or start Zellij on a connected computer.");
  }

  return {
    open, leave, draw, restore, listed, keep, unshare, minimized,
    // A managed name no longer identifies this session. Only the server
    // changes room links and agent pins. Drop our local shortcuts everywhere.
    retire(machine, session) {
      const pair = { machine, session };
      if (samePair(attached, pair)) detach("The session changed. Choose a terminal to view it.");
      if (samePair(resting, pair)) resting = null;
      if (samePair(offer, pair)) offer = null;
      if (dialog.open && (samePair(asking.pair, pair) || samePair(asking.expect, pair))) dialog.close();
      for (const m of memory.values()) m.extra = m.extra.filter(t => !samePair(t, pair));
      save();
    },
    shown: () => !dock.hidden,
    // True when a phone shows the terminals instead of the conversation.
    covers: () => !dock.hidden && !minimized(),
    attached: () => !!attached,
    forget(ids) {
      let changed = false;
      for (const id of memory.keys()) if (!ids.has(id)) changed = memory.delete(id);
      if (changed) save();
    },
  };
}
