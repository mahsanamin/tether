// Only a live address from the connector can become a room agent or pin.
import { button, node, options } from "./dom.js?v=71";

export const sameTab = (a, b) => !!a && !!b && a.id === b.id && a.name === b.name;
const pair = t => JSON.stringify([t.machine, t.session]);
const key = t => t ? JSON.stringify([t.machine, t.session, t.tab?.id, t.tab?.name]) : "";
const place = t => t.session + " · " + t.machine;

export function roomTabs(machines, isProgress) {
  const sessions = [];
  for (const m of machines) {
    if (m.error || m.reported === false) continue;
    for (const s of m.sessions) {
      if (s.exited || s.changing || isProgress(m.name, s.name)) continue;
      const names = s.tabs || [], tabs = [];
      for (const name of new Set(names)) {
        const duplicate = names.indexOf(name) !== names.lastIndexOf(name);
        const hits = (s.room_tabs || []).filter(t => t.name === name && /^[a-f0-9]{32}$/.test(t.id));
        const tab = hits.length === 1 && !duplicate && s.exited === false && m.room_tabs === true ? hits[0] : null;
        const reason = tab ? "" : !m.room_tabs ? "Update connector" : duplicate ? "Duplicate name" : "Unavailable";
        tabs.push({ machine: m.name, session: s.name, tab: tab || { name }, reason });
      }
      sessions.push({ machine: m.name, session: s.name, tabs });
    }
  }
  return sessions;
}

// Keep the draft address separate from the results. A hidden pin or a
// legacy session link never becomes a row.
export function createTabPicker(field, inventory) {
  const controls = node("div", null, "tab-controls");
  const label = node("label", "Session"), scope = node("div", null, "tab-scope");
  const filter = node("select"), caption = node("span");
  filter.id = label.htmlFor = field.id + "-filter";
  // The native select handles the menu. Its visible caption can wrap on phones.
  caption.setAttribute("aria-hidden", "true");
  scope.append(caption, filter);
  controls.append(label, scope);

  const panel = node("div", null, "tab-panel"), search = node("input");
  const list = node("div", null, "tab-list"), empty = node("div", null, "tab-empty");
  search.id = field.id + "-search";
  search.type = "search";
  search.autocomplete = "off";
  search.autocapitalize = "none";
  search.spellcheck = false;
  list.id = field.id + "-list";
  list.setAttribute("role", "listbox");
  list.setAttribute("aria-label", "Tabs");
  search.setAttribute("aria-controls", list.id);
  empty.setAttribute("role", "status");
  panel.append(search, list, empty);
  const info = node("div", null, "tab-info"), note = node("span");
  const clear = button("", () => {
    choose(selected ? null : initial);
    if (clear.hidden) filter.focus();
  });
  note.setAttribute("role", "status");
  info.append(note, clear);
  const body = node("div", null, "tab-body");
  body.append(panel, info);
  field.append(controls, body);

  let machine, optional, initial, selected, current, snapshot;
  let sessions = [], all = [], items = [];
  const value = () => selected?.tab && all.find(t => !t.reason && key(t) === key(selected));
  const changed = () => key(selected) !== key(initial);
  const choices = () => [...list.querySelectorAll("button:enabled")];

  function mark() {
    const live = value();
    let checked;
    for (const row of list.children) {
      const on = !!live && row.value === key(live);
      row.setAttribute("aria-selected", String(on));
      if (on) checked = row;
      row.tabIndex = -1;
    }
    const entry = checked || list.querySelector("button:not([disabled])");
    if (entry) entry.tabIndex = 0;
    const saved = initial && !changed();
    const text = !selected ? initial ? "Pin will be removed on save." : ""
      : !selected.tab ? "Choose a tab to update this session pin."
      : !live ? (saved ? "Pinned" : "Selected") + " tab “" + selected.tab.name + "” is unavailable."
      : checked ? "" : (saved ? "Pinned" : "Selected") + " · " + selected.tab.name
        + (current && pair(selected) === pair(current) ? "" : " · " + (machine ? selected.session : place(selected)));
    if (note.textContent !== text) note.textContent = text;
    clear.hidden = !optional || (!selected && !initial);
    clear.textContent = !selected ? "Undo" : initial ? "Unpin" : "Clear pin";
    info.hidden = !text && clear.hidden;
    // A separate reminder would make even a one-tab session grow on search.
    if (list.hidden && items.length && live && !optional) info.hidden = true;
    return checked;
  }
  function choose(t) {
    if (key(t) === key(selected)) return;
    selected = t;
    mark();
    field.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function results() {
    const words = search.value.toLowerCase().split(/\s+/).filter(Boolean);
    // Keep the centered dialog still as matches disappear. Measure the
    // unfiltered rows once, including wrapped names, and respect the viewport.
    if (!words.length || !items.length) body.style.minHeight = "";
    else if (!body.style.minHeight) {
      const height = list.getBoundingClientRect().height;
      const fixed = body.getBoundingClientRect().height - height;
      body.style.minHeight = `calc(${fixed}px + min(${height}px, var(--tab-limit)))`;
    }
    const visible = items.filter(t => {
      const text = current ? t.tab.name : t.tab.name + " " + place(t);
      return words.every(word => text.toLowerCase().includes(word));
    });
    const before = list.contains(document.activeElement) && document.activeElement.value;
    list.replaceChildren(...visible.map(t => {
      const row = button(null, () => choose(t));
      row.setAttribute("role", "option");
      row.value = key(t);
      row.disabled = !!t.reason;
      const check = node("span", null, "tab-check");
      check.setAttribute("aria-hidden", "true");
      row.append(check, node("bdi", t.tab.name));
      if (!current) row.append(node("span", machine ? t.session : place(t), "tab-place"));
      if (t.reason) row.append(node("span", t.reason, "tab-reason"));
      return row;
    }));
    list.hidden = !visible.length;
    empty.hidden = !!visible.length;
    empty.textContent = visible.length ? "" : items.length ? "No matching tabs. Try again."
      : current ? "No live tabs here. Check the connector or choose another session."
      : "No live tabs. Start a Zellij session or check the connector.";
    const checked = mark();
    const focused = before && choices().find(row => row.value === before);
    if (before) (focused || search).focus({ preventScroll: true });
    const reveal = focused || checked;
    list.scrollTop = reveal ? reveal.offsetTop - (list.clientHeight - reveal.offsetHeight) / 2 : 0;
  }

  function showSession() {
    const title = current ? place(current) : "All sessions" + (machine ? " · " + machine : "");
    caption.textContent = title;
    search.placeholder = current ? "Filter by tab name" : "Search tabs, sessions or machines";
    search.setAttribute("aria-label", search.placeholder);
    items = current ? all.filter(t => pair(t) === pair(current)) : all;
    results();
  }
  function refresh() {
    const next = inventory().filter(t => machine === undefined || t.machine === machine);
    const stamp = JSON.stringify(next);
    if (stamp === snapshot) return;
    snapshot = stamp;
    sessions = next;
    all = sessions.flatMap(s => s.tabs);
    const filters = sessions.map(s => [pair(s), place(s)]);
    const missing = current && !sessions.some(s => pair(s) === pair(current));
    if (missing) filters.push([pair(current), place(current) + " (unavailable)"]);
    options(filter, [["", "All sessions"], ...filters], current ? pair(current) : "");
    if (missing) filter.selectedOptions[0].disabled = true;
    showSession();
  }

  filter.onchange = e => {
    e.stopPropagation();
    current = sessions.find(s => pair(s) === filter.value);
    search.value = "";
    // Never save a pending choice hidden by a different session. Fall back
    // to the original pin, including a session-only link, until another pick.
    const reset = current && selected && changed() && pair(selected) !== pair(current);
    if (reset) selected = initial;
    showSession();
    if (reset) field.dispatchEvent(new Event("change", { bubbles: true }));
  };
  search.oninput = results;
  search.onchange = e => e.stopPropagation();
  panel.onkeydown = e => {
    if (e.isComposing) return;
    if (e.key === "Escape" && search.value) {
      e.preventDefault();
      search.focus();
      search.value = "";
      results();
      return;
    }
    const typing = e.target === search;
    if (typing && e.key === "Enter") {
      e.preventDefault();
      if (!search.value.trim() || e.repeat) return;
      const rows = choices();
      rows[0]?.focus();
      if (rows.length === 1) rows[0].click();
      return;
    }
    if (!["ArrowDown", "ArrowUp"].includes(e.key) && (typing || !["Home", "End"].includes(e.key))) return;
    e.preventDefault();
    const rows = choices(), at = rows.indexOf(e.target);
    const index = e.key === "Home" ? 0 : e.key === "End" ? rows.length - 1
      : e.key === "ArrowDown" ? Math.min(at + 1, rows.length - 1) : typing ? rows.length - 1 : Math.max(0, at - 1);
    rows[index]?.focus();
  };

  return {
    open({ host, target, session, allowNone = false } = {}) {
      machine = host;
      optional = allowNone;
      initial = selected = target || null;
      current = target || session;
      search.value = "";
      snapshot = null;
      refresh();
      if (session && !target && !optional && items.length === 1 && !items[0].reason) {
        selected = items[0];
        mark();
      }
    },
    refresh, value, changed,
    pin() {
      if (!selected) return { terminal: "" };
      const t = value();
      return t && { terminal: t.session, tab: t.tab };
    },
    problem() {
      if (!selected) {
        if (optional) return "";
        return items.some(t => !t.reason) ? "Choose a live tab." : "No verified tabs here. Check the session, connector and Zellij version.";
      }
      return value() ? "" : "This tab is unavailable. Choose another tab" + (optional ? " or clear the pin." : ".");
    },
    focus: () => filter.focus(),
  };
}
