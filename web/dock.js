// Rooms can show one agent at a time. A session-only link has no authority
// to attach a tab. The owner must choose and save its target first.
import { el, options } from "./dom.js?v=60";
import { sameTab } from "./room-tabs.js?v=60";

export function agentTab(a, progress) {
  return {
    agent: a.id, name: a.name, machine: a.machine, session: progress ? a.session : a.terminal,
    progress: !!progress, tab: progress ? null : a.tab,
    label: "@" + a.name + (progress ? " progress" : ""),
  };
}
const key = t => JSON.stringify([t.agent, t.progress, t.machine, t.session, t.tab?.id, t.tab?.name]);
const targets = r => r.agents.flatMap(a => [
  a.terminal && agentTab(a, false), a.session && agentTab(a, true),
].filter(Boolean));

export function createDock(ctx) {
  const { terms } = ctx;
  const dock = el("room-terminals"), picker = el("room-agent-switch"), back = el("return-room");
  const show = el("show-terminals"), empty = el("room-terminal-empty");
  let shownRoom, attached, drawn;

  function listed(t) {
    const m = ctx.machines().find(m => m.name === t.machine);
    if (!m || m.error || m.reported === false || terms.changing(t.machine, t.session)) return false;
    const s = m.sessions.find(s => s.name === t.session && !s.exited);
    if (!s || s.changing) return false;
    if (t.progress) return ctx.isProgress(t.machine, t.session);
    return ctx.supports("room_tabs") && !ctx.isProgress(t.machine, t.session) && m.room_tabs === true
      && !!t.tab && s.exited === false && s.tabs?.filter(name => name === t.tab.name).length === 1
      && s.room_tabs?.filter(tab => sameTab(t.tab, tab)).length === 1;
  }

  function detach(message = "") {
    if (attached) terms.close();
    attached = null;
    empty.textContent = message;
  }
  function leave() {
    if (dock.hidden) return;
    detach();
    shownRoom = drawn = null;
    dock.hidden = back.hidden = true;
    el("toggle-agents").setAttribute("aria-expanded", "false");
    picker.replaceChildren();
    draw(ctx.room());
  }
  function release(message) {
    detach(message || "Detached. The process keeps running. Select the agent to view it again.");
    draw(ctx.room());
    picker.focus({ preventScroll: true });
  }

  function open(choice) {
    const r = ctx.room();
    if (!ctx.isOpen(r) || !ctx.viewing()) return false;
    const items = targets(r);
    if (!items.length) return false;
    // Always use the current record. A stale button can never switch to a new pin.
    const t = choice ? items.find(item => key(item) === key(choice)) : items.length === 1 ? items[0] : null;
    if (choice && !t) return false;
    if (t && !t.progress && !t.tab) {
      const a = r.agents.find(a => a.id === t.agent);
      if (a) ctx.choose(a);
      return true;
    }
    ctx.opening();
    shownRoom = r.id;
    dock.hidden = false;
    detach("Choose an agent to view its terminal.");
    if (t && ctx.online() && listed(t)) {
      attached = t;
      terms.open(t.machine, t.session, null, { ...t, detach: release });
    } else if (t) {
      empty.textContent = t.progress ? "Progress is unavailable. Check the chat for the result."
        : t.label + " is unavailable. Check the computer and tab, or change the tab under Agents.";
    }
    draw(r);
    (picker.parentElement.hidden ? back : picker).focus({ preventScroll: true });
    return true;
  }

  function draw(r) {
    if (!dock.hidden && (!ctx.viewing() || shownRoom !== r?.id || !ctx.isOpen(r))) return leave();
    const items = ctx.isOpen(r) ? targets(r) : [];
    back.hidden = dock.hidden;
    show.hidden = !dock.hidden || !items.length;
    show.textContent = items.length === 1 ? (items[0].progress ? "Progress" : "Terminal") : "Terminals";
    show.title = items.length === 1 ? "Open " + items[0].label : "Choose an agent terminal";
    if (dock.hidden) return;
    if (attached && ctx.online() && (!items.some(t => key(t) === key(attached)) || !listed(attached))) {
      detach(attached.progress ? "Progress ended. Check the chat for the result."
        : "The saved tab changed or went offline. Check the agent before reopening.");
    }
    const state = JSON.stringify([items, attached, ctx.online()]);
    if (drawn === state) return;
    drawn = state;
    // Do not disturb an open native menu when unrelated messages arrive.
    options(picker, [["", "Choose an agent"], ...items.map(t => [key(t), t.label + (!t.tab && !t.progress ? " · Choose tab" : "")])],
      attached ? key(attached) : "");
    picker.parentElement.hidden = !items.length || (!!attached && items.length === 1);
    picker.disabled = !ctx.online();
    picker.onchange = () => {
      const item = items.find(t => key(t) === picker.value);
      picker.value = attached ? key(attached) : "";
      if (item) open(item);
    };
  }
  show.onclick = () => open();
  return {
    open, leave, draw, listed,
    retire(machine, session) {
      if (attached?.machine === machine && attached.session === session) release("The session changed. Check the agent before reopening.");
    },
    shown: () => !dock.hidden,
    attached: () => !!attached,
  };
}
