// A standalone choice always carries the connector's exact ID and name.
// Older connectors can identify unique room tabs, even in a partial list.
import { button, el, node } from "./dom.js?v=100";
import { requestId } from "./management.js?v=100";
import { sameTab } from "./room-tabs.js?v=100";
import { matches } from "./picker.js?v=100";

const labels = new Map([
  ["held", "Held"], ["exited", "Exited"], ["floating", "Floating pane"],
  ["split", "Split panes"], ["synchronized", "Synchronized"],
]);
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
  const reasons = valid && standalone && Array.isArray(row.tab_reasons) && row.tab_reasons.length === tabs.length
    ? tabs.map((t, i) => t.id ? null : labels.get(row.tab_reasons[i])) : [];
  const missing = tabs.filter(t => !t.id).length;
  const help = !missing || reasons.some(Boolean) ? "" : missing === tabs.length
    ? "The connector reported titles without verified tab IDs. Update the connector and any SSH bridge. Check for Zellij 0.43.1, 0.46.1 or 0.46.2 and one live terminal pane per tab."
    : !standalone && new Set(names).size < names.length
    ? "Update the connector to switch between tabs with the same title. Only verified tabs can open."
    : "Only verified tabs can open. Check for split, floating or synchronized panes.";
  const createHelp = machine.create_tabs !== true
    ? machine.transport === "ssh"
      ? "New tab needs updated connectors with new terminals allowed on both ends of SSH."
      : "To create tabs, update the connector and enable --allow-new-tabs."
    : !valid || !standalone ? "New tab needs a current Zellij tab list."
    : tabs.length >= 200 ? "Close a tab in Zellij before creating another." : "";
  return { tabs, standalone, help, createHelp, reasons };
}

export function createTerminalTabs({ current, inventory, select, send, notify }) {
  const trigger = el("term-tabs"), dialog = el("term-tabs-dialog");
  const filter = el("term-tabs-filter"), list = el("term-tabs-list"), status = el("term-tabs-status");
  const create = el("term-tabs-new");
  const uncertain = "New tab not confirmed. It may exist. Check the tab list before trying again.";
  let owner, stamp, pending, outcome, unsure;

  function dismiss() {
    if (pending) pending.switchOnSuccess = false;
    // Losing the stream can close this dialog immediately after the warning.
    if (owner && unsure && (!owner.stream || current() !== owner)) {
      notify(owner.session + " on " + owner.machine + ". " + outcome);
    }
    if (dialog.open) dialog.close();
    owner = null;
  }

  function result(type, p) {
    if (!pending || !Object.entries(pending.target).every(([k, v]) => p[k] === v)) return;
    const job = pending;
    clearTimeout(job.timer);
    pending = null;
    const here = current() === job.view && job.view.stream === p.stream;
    const state = here ? inventory(job.view) : null;
    const tab = type === "term_tab_created" && state?.standalone && validId(p.tab?.id)
      && Object.keys(p.tab).length === 2 && !job.ids.has(p.tab.id)
      && state.tabs.find(t => sameTab(t, p.tab));
    if (tab && job.switchOnSuccess && dialog.open && owner === job.view) {
      dismiss();
      select(tab);
      return;
    }
    const failed = type === "term_tab_create_failed";
    const message = tab ? tab.name + " was created. Choose it in Tabs."
      : failed && p.message ? p.message : uncertain;
    if (here && dialog.open && owner === job.view) {
      outcome = message;
      unsure = !tab && (!failed || p.code === "unconfirmed");
      draw();
    } else {
      notify(p.session + " on " + p.machine + ". " + message);
      draw();
    }
  }

  function interrupted() {
    if (pending) result("term_tab_create_failed", { ...pending.target, code: "unconfirmed", message: uncertain });
  }

  create.onclick = () => {
    if (pending || unsure || !dialog.open || !owner?.stream || current() !== owner) return;
    const { tabs, createHelp } = inventory(owner);
    if (createHelp !== "") return draw();
    const { machine, session, stream } = owner;
    const target = { request: requestId(), machine, session, stream };
    pending = { target, view: owner, ids: new Set(tabs.map(t => t.id)), switchOnSuccess: true,
      timer: setTimeout(interrupted, 40000) };
    draw();
    if (!send("term_create_tab", target)) result("term_tab_create_failed",
      { ...target, code: "offline", message: "Offline. No tab was requested." });
  };

  function draw(reveal = false) {
    if (!dialog.open || !owner) return;
    const { tabs, help, createHelp, reasons = [] } = inventory(owner);
    create.disabled = !!pending || unsure || !owner.stream || createHelp !== "";
    const native = reasons.some(Boolean) ? owner.tab
      ? "Choose Show full session to use Zellij controls for disabled tabs."
      : "Close Tabs to use Zellij controls for disabled tabs." : "";
    const feedback = pending ? (pending.view === owner ? "Creating a new shell tab…" : "Another tab is being created.")
      : outcome || help || [native, createHelp].filter(Boolean).join(" ");
    const next = JSON.stringify([tabs, reasons, feedback, filter.value, owner.stream]);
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
      if (!tab.id) row.append(node("small", reasons[index] || "Unavailable"));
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
    status.textContent = (query && !count && !pending && !outcome ? "No matching tabs. Try another name." : feedback)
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
    outcome = "";
    unsure = false;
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
  return { update, dismiss, result, interrupted };
}
