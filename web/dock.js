// Rooms can show one agent at a time. A session-only link has no authority
// to attach a tab. The owner must choose and save its target first.
import { button, el, node, options } from "./dom.js?v=100";
import { portrait } from "./identity.js?v=100";
import { itemKey } from "./links.js?v=100";
import { sameTab } from "./room-tabs.js?v=100";

export function agentTab(a, progress) {
  return {
    agent: a.id, name: a.name, machine: a.machine, session: progress ? a.session : a.terminal,
    progress: !!progress, readOnly: !!a.zellij_session, tab: progress ? null : a.tab,
    label: "@" + a.name + (progress ? " progress" : ""),
  };
}
export function tabTarget(room, t) {
  if (!t) return { room, panel: "terminals" };
  return { room, agent: t.agent, ...t.progress ? { progress: itemKey("progress", t.machine, t.session) } : { tab: t.tab?.id } };
}
const key = t => t ? JSON.stringify([t.agent, t.progress, t.machine, t.session, t.tab?.id, t.tab?.name]) : "";
const targets = r => r.agents.flatMap(a => [
  a.terminal && !a.tab_error && agentTab(a, false), a.session && agentTab(a, true),
].filter(Boolean));

export function createDock(ctx) {
  const { terms } = ctx;
  const dock = el("room-terminals"), picker = el("room-agent-switch"), back = el("return-room");
  const show = el("show-terminals"), empty = el("room-terminal-empty");
  const choices = node("div", null, "agent-terminal-list");
  choices.hidden = true;
  empty.after(choices);
  let shownRoom, attached, drawn, preview;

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
    shownRoom = drawn = preview = null;
    dock.hidden = back.hidden = true;
    el("toggle-agents").setAttribute("aria-expanded", "false");
    picker.replaceChildren();
    draw(ctx.room());
  }
  function release(message) {
    detach(message || "Detached. The process keeps running. Select the agent to view it again.");
    draw(ctx.room());
    (choices.querySelector("button:enabled") || picker).focus({ preventScroll: true });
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
    preview = null;
    ctx.opening(t);
    shownRoom = r.id;
    dock.hidden = false;
    detach("Choose an agent to view its terminal.");
    if (t && ctx.online() && listed(t)) {
      // Size the screen with the active toolbar before requesting the stream.
      choices.hidden = true;
      picker.parentElement.hidden = items.length === 1;
      attached = t;
      terms.open(t.machine, t.session, null, {
        ...t, detach: release,
        valid: () => attached === t && !dock.hidden && ctx.viewing() && ctx.online()
          && ctx.room()?.id === r.id && ctx.isOpen(ctx.room())
          && targets(ctx.room()).some(item => key(item) === key(t)) && listed(t),
      });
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
    const found = preview && items.filter(t => {
      const target = tabTarget(r.id, t);
      return t.agent === preview.agent && target.tab === preview.tab && target.progress === preview.progress;
    });
    const choice = found?.length === 1 ? found[0] : null;
    const ready = choice && ctx.online() && listed(choice);
    const offer = !attached && !preview?.agent && items.length > 1;
    const agents = offer && items.map(t => {
      const { name, icon, color, provider } = r.agents.find(a => a.id === t.agent);
      return { name, icon, color, provider, available: !t.tab && !t.progress || listed(t) };
    });
    const state = JSON.stringify([items, attached, preview, ready, ctx.online(), agents]);
    if (drawn === state) return;
    drawn = state;
    if (preview) {
      if (choice) {
        const title = [choice.label, choice.tab?.name, choice.session, choice.machine].filter(Boolean).join(" · ");
        const start = button("Open terminal", () => {
          if (start.isConnected && ctx.online() && listed(choice)) open(choice);
        }, "primary");
        start.disabled = !ready;
        empty.replaceChildren(node("strong", title), node("p", ready ? !choice.progress && !choice.readOnly && terms.typesAgain(choice.machine, choice.session, choice.tab)
          ? "Typing turns on once the terminal is verified." : "Opens view only."
          : "This terminal is unavailable. Check the computer and tab."), start);
      } else empty.textContent = preview.agent ? "This agent terminal has changed or is no longer available."
        : items.length ? "Choose an agent to view its terminal." : "No agent terminals are available in this room.";
    }
    // Do not disturb an open native menu when unrelated messages arrive.
    options(picker, [["", "Choose an agent"], ...items.map(t => [key(t), t.label + (!t.tab && !t.progress ? " · Choose tab" : "")])],
      key(attached || choice));
    choices.hidden = !offer;
    choices.replaceChildren(...(offer ? items.map((t, i) => {
      const a = agents[i];
      const detail = [t.session, t.tab?.name, t.machine, t.readOnly || t.progress ? "View only" : "",
        !a.available ? "Unavailable" : !t.tab && !t.progress ? "Choose tab" : ""].filter(Boolean).join(" · ");
      const pick = button("", () => { if (pick.isConnected && ctx.online()) open(t); });
      const text = node("span", t.label);
      text.append(node("small", detail));
      pick.append(portrait(a), text);
      pick.disabled = !a.available || !ctx.online();
      return pick;
    }) : []));
    picker.parentElement.hidden = offer || !items.length || (!!attached && items.length === 1);
    picker.disabled = !ctx.online();
    picker.onchange = () => {
      const item = items.find(t => key(t) === picker.value);
      picker.value = key(attached || choice);
      if (item) open(item);
    };
  }
  show.onclick = () => open();
  return {
    open, leave, draw, listed,
    // A restored link may name exactly one tab. Showing it cannot open it,
    // even when it is the only target or new machine data arrives later.
    preview(target) {
      if (!ctx.isOpen(ctx.room())) return false;
      preview = target;
      shownRoom = target.room;
      dock.hidden = false;
      draw(ctx.room());
      return true;
    },
    retire(machine, session) {
      if (attached?.machine === machine && attached.session === session) release("The session changed. Check the agent before reopening.");
    },
    shown: () => !dock.hidden,
    target: () => !dock.hidden && (preview || tabTarget(shownRoom, attached)),
    attached: () => !!attached,
  };
}
