// A tab name is a label. Only an exact live address from the connector can
// become a room agent, a pin or a focused open.
import { searchable } from "./agents.js?v=64";
import { node, options } from "./dom.js?v=64";

export const sameTab = (a, b) => !!a && !!b && a.id === b.id && a.name === b.name;
const pair = t => JSON.stringify([t.machine, t.session]);
const key = t => t ? JSON.stringify([t.machine, t.session, t.tab?.id, t.tab?.name]) : "";
const label = t => [t.tab?.name, t.session, t.machine].filter(Boolean).join(" · ");

export function roomTabs(machines, isProgress) {
  const rows = [];
  for (const m of machines) {
    if (m.error || m.reported === false) continue;
    for (const s of m.sessions) {
      if (s.exited || s.changing || isProgress(m.name, s.name)) continue;
      const names = s.tabs || [];
      for (const name of names) {
        const hits = (s.room_tabs || []).filter(t => t.name === name && /^[a-f0-9]{32}$/.test(t.id));
        const tab = hits.length === 1 && names.indexOf(name) === names.lastIndexOf(name)
          && s.exited === false && m.room_tabs === true ? hits[0] : null;
        rows.push({ machine: m.name, session: s.name, tab: tab || { name },
          reason: tab ? "" : m.room_tabs ? "Unavailable" : "Update connector" });
      }
    }
  }
  return rows;
}

// One picker for first agent, additional member, optional chat pin and edits.
// An explicit session filter narrows the tab list. It never chooses a sibling.
export function createTabPicker(select, rows) {
  const filter = node("select", null, "session-filter");
  filter.id = select.id + "-filter";
  filter.setAttribute("aria-label", "Filter by session (optional)");
  select.before(filter);
  const search = searchable(select, "tabs, sessions or machines", true);
  const controls = node("div", null, "tab-filters");
  filter.before(controls);
  controls.append(search.box, filter);
  let machine, optional, initial, selected, all = [], items = [], current = "", filters;
  const value = () => all.find(t => key(t) === select.value && !t.reason);
  const changed = () => select.value !== key(initial);

  function draw(want = select.value) {
    all = rows().filter(t => !machine || t.machine === machine);
    const sessions = new Map(all.map(t => [pair(t), t.session + " · " + t.machine]));
    if (current && !sessions.has(current)) {
      const [host, session] = JSON.parse(current);
      sessions.set(current, session + " · " + host + " (unavailable)");
    }
    const next = JSON.stringify([...sessions]);
    if (filters !== next || filter.value !== current) {
      options(filter, [["", "All sessions"], ...sessions], current);
      filters = next;
    }
    items = all.filter(t => !current || pair(t) === current);
    const list = items.map(t => ({ value: key(t), label: label(t) + (t.reason ? " · " + t.reason : ""), disabled: !!t.reason }));
    if (want && selected && !list.some(i => i.value === want)) {
      const status = !selected.tab ? "choose a tab to open"
        : all.some(t => key(t) === want && !t.reason) ? "current selection" : "unavailable";
      list.push({ value: want, label: label(selected) + " (" + status + ")", retained: true });
    }
    const prompt = optional ? "No terminal" : items.length ? "Choose a tab" : "No live tabs";
    search.set([{ value: "", label: prompt }, ...list], want);
  }
  select.addEventListener("change", () => { selected = value(); });
  filter.onchange = () => {
    current = filter.value;
    search.clear();
    // Keep an existing pin until it is deliberately replaced or cleared.
    if (!optional && selected && current && pair(selected) !== current) {
      selected = null;
      draw("");
      select.dispatchEvent(new Event("change", { bubbles: true }));
    } else draw();
  };

  return {
    open({ host, target, session, allowNone = false } = {}) {
      machine = host;
      optional = allowNone;
      initial = selected = target || null;
      current = session ? pair(session) : "";
      search.clear();
      draw(key(initial));
      if (session && !target && !optional && items.length === 1 && !items[0].reason) {
        selected = items[0];
        select.value = key(selected);
      }
    },
    refresh: () => draw(),
    value, changed,
    pin() {
      const t = value();
      return t ? { terminal: t.session, tab: t.tab } : { terminal: "" };
    },
    problem() {
      if (!select.value) {
        if (optional) return "";
        return items.some(t => !t.reason) ? "Choose a live tab." : "No verified tabs here. Check the session, connector and Zellij version.";
      }
      return value() ? "" : "This tab is unavailable. Choose another tab" + (optional ? " or No terminal." : ".");
    },
    focus: () => search.box.focus(),
  };
}
