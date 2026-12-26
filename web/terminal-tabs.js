// A standalone choice always carries the connector's exact ID and name.
// Older connectors can identify unique room tabs, even in a partial list.
import { button, el, node } from "./dom.js?v=74";
import { sameTab } from "./room-tabs.js?v=74";
import { matches } from "./picker.js?v=74";

const validId = id => typeof id === "string" && /^[a-f0-9]{32}$/.test(id);
const validName = name => typeof name === "string" && name && name === name.trim()
  && [...name].length <= 80 && !/[\p{C}\p{Zl}\p{Zp}]/u.test(name);

export function terminalTabs(machine, session) {
  const rows = machine?.sessions.filter(s => s.name.toLowerCase() === session.toLowerCase()) || [];
  const row = rows.length === 1 && rows[0].name === session && rows[0].exited === false ? rows[0] : null;
  const names = Array.isArray(row?.tabs) ? row.tabs : [];
  const unavailable = names.map(name => ({ name }));
  if (machine?.room_tabs !== true) return { tabs: unavailable,
    help: "This connector cannot switch tabs. Update Tether on the computer and any SSH bridge, then reconnect." };
  if (!row || !names.length || !machine.reported || machine.error) return { tabs: [],
    help: "No tabs reported for this session. Check the connector and Zellij." };

  const standalone = "session_tabs" in row;
  const source = (standalone ? row.session_tabs : row.room_tabs) || [];
  const ids = new Set();
  const valid = Array.isArray(source) && names.length <= (standalone ? 200 : 50)
    && (standalone ? source.length === names.length : source.length <= names.length)
    && source.every((tab, index) => {
      if (!validName(tab?.name)) return false;
      if (standalone) {
        if (names[index] !== tab.name) return false;
        if (!("id" in tab)) return Object.keys(tab).length === 1;
      } else if (names.filter(n => n === tab.name).length !== 1
        || source.filter(t => t?.name === tab.name).length !== 1) return false;
      if (!validId(tab.id) || ids.has(tab.id) || Object.keys(tab).length !== 2) return false;
      ids.add(tab.id);
      return true;
    });
  const tabs = !valid ? unavailable : standalone ? source
    : unavailable.map(t => source.find(s => s.name === t.name) || t);
  const missing = tabs.filter(t => !t.id).length;
  const help = !missing ? "" : missing === tabs.length
    ? "The connector reported titles without verified tab IDs. Update the connector and any SSH bridge. Check for Zellij 0.43.1 or 0.46.2 and one live terminal pane per tab."
    : !standalone && new Set(names).size < names.length
    ? "Update the connector to switch between tabs with the same title. Only verified tabs can open."
    : "Only verified tabs can open. Check for split, floating or synchronized panes.";
  return { tabs, standalone, help };
}

export function createTerminalTabs({ current, inventory, select }) {
  const trigger = el("term-tabs"), dialog = el("term-tabs-dialog");
  const filter = el("term-tabs-filter"), list = el("term-tabs-list"), status = el("term-tabs-status");
  let owner, stamp;

  function dismiss() {
    if (dialog.open) dialog.close();
    owner = null;
  }

  function draw(reveal = false) {
    if (!dialog.open || !owner) return;
    const { tabs, help } = inventory(owner);
    const next = JSON.stringify([tabs, help, filter.value, owner.stream]);
    if (stamp === next) return;
    stamp = next;
    const before = list.contains(document.activeElement) && document.activeElement.value;
    const query = filter.value.trim();
    filter.hidden = tabs.length < 2 && !query;
    list.replaceChildren();
    let selected, focused;
    tabs.forEach((tab, index) => {
      const number = String(index + 1);
      if (query && !matches(query, [tab.name, number])) return;
      const row = button(null, () => {
        // A live poll can replace this row between pointer down and click.
        if (!dialog.open || !list.contains(row) || current() !== owner || !tab.id) return;
        if (!inventory(owner).tabs.some(t => sameTab(t, tab))) return draw();
        const active = owner.stream && sameTab(owner.tab, tab);
        dismiss();
        if (!active) select(tab);
      });
      row.disabled = !tab.id;
      row.value = tab.id || "";
      row.append(node("span", number, "term-tab-number"), node("bdi", tab.name));
      if (!tab.id) row.append(node("small", "Unavailable"));
      else if (owner.stream && sameTab(owner.tab, tab)) {
        selected = row;
        row.setAttribute("aria-current", "true");
        row.append(node("small", "Current"));
      }
      if (before && before === tab.id) focused = row;
      list.append(row);
    });
    const count = list.childElementCount;
    list.hidden = !count;
    status.textContent = query && !count ? "No matching tabs. Try another name." : help
      || (query ? count + " of " + tabs.length + " tabs" : tabs.length === 1 ? "1 tab" : tabs.length + " tabs");
    if (before) (focused || el("term-tabs-close")).focus({ preventScroll: true });
    if (reveal || query) list.scrollTop = 0;
    (focused || (reveal ? selected : null))?.scrollIntoView({ block: "nearest" });
  }

  function update() {
    const view = current();
    trigger.hidden = !view;
    trigger.disabled = !view || (!view.stream && !view.tab);
    if (!dialog.open) return;
    if (view !== owner || trigger.disabled) dismiss();
    else draw();
  }
  trigger.onclick = () => {
    const t = current();
    if (!t || trigger.disabled || dialog.open) return;
    owner = t;
    el("term-more").open = false;
    el("term-tabs-target").textContent = t.session + " on " + t.machine;
    el("term-tabs-session").hidden = !t.tab;
    filter.value = "";
    stamp = null;
    dialog.showModal();
    draw(true);
  };
  el("term-tabs-session").onclick = () => {
    if (!dialog.open || !owner?.tab || current() !== owner) return;
    dismiss();
    select(null);
  };
  el("term-tabs-close").onclick = dismiss;
  dialog.oncancel = dismiss;
  filter.oninput = () => draw();
  dialog.onkeydown = event => {
    if (event.isComposing) return;
    if (event.key === "Escape") {
      event.preventDefault();
      dismiss();
      return;
    }
    const search = event.target === filter;
    if (!["ArrowDown", "ArrowUp"].includes(event.key) && (search || !["Home", "End"].includes(event.key))) return;
    event.preventDefault();
    const buttons = [...list.querySelectorAll("button:enabled")];
    const index = buttons.indexOf(event.target);
    const next = event.key === "Home" ? 0 : event.key === "End" ? buttons.length - 1
      : event.key === "ArrowDown" ? Math.min(index + 1, buttons.length - 1)
      : index < 0 ? buttons.length - 1 : Math.max(0, index - 1);
    buttons[next]?.focus();
  };
  return { update, dismiss };
}
