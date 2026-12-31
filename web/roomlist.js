// The room list tools: search, status filters and hiding the list on a desktop.
// They only choose what is listed. The open room never changes from here.
import { button, el, node } from "./dom.js?v=100";
import { linkTo } from "./links.js?v=100";

export const statusOf = r => r.status || "open";
const LABELS = { open: "Open", closed: "Closed", archived: "Archived" };
const HIDDEN = "tether-room-list";

// Rooms can share a title. Enough of the id tells them apart, or an empty string.
export function roomTag(r, rooms) {
  const twins = rooms.filter(o => o !== r && o.id !== r.id && o.title.toLowerCase() === r.title.toLowerCase());
  if (!twins.length) return "";
  let n = 6;
  while (n < r.id.length && twins.some(o => o.id.startsWith(r.id.slice(0, n)))) n++;
  return "ID " + r.id.slice(0, n);
}

export function createRoomList(changed, destination) {
  const search = el("find-room"), tabs = el("room-filter"), list = el("room-list"), none = el("rooms-none");
  let status = "open", collapsed = false;
  try { collapsed = localStorage.getItem(HIDDEN) === "hidden"; } catch {}

  function choose(id) {
    status = id;
    changed(id);
  }
  const chips = Object.entries(LABELS).map(([id, label]) => {
    const b = node("a", label);
    b.dataset.status = id;
    return b;
  });
  tabs.append(...chips);

  const words = () => search.value.toLowerCase().split(/\s+/).filter(Boolean);
  function matches(r) {
    const text = [r.title, r.id, r.brief, r.source_url, r.machine, r.project, r.now,
      ...r.agents.flatMap(a => [a.name, a.machine, a.project, a.terminal, a.tab?.name]), ...(r.members || []).map(m => m.name),
      ...(r.terminals || []).flatMap(t => [t.machine, t.session])].filter(Boolean).join("\n").toLowerCase();
    return words().every(w => text.includes(w));
  }

  search.oninput = () => changed();
  search.onkeydown = e => {
    if (e.isComposing) return;
    const first = list.querySelector("[data-room]");
    if (e.key === "ArrowDown" && first) {
      e.preventDefault();
      first.focus();
    } else if (e.key === "Enter" && first && search.value.trim()) {
      e.preventDefault();
      first.click();
    } else if (e.key === "Escape" && search.value) {
      e.preventDefault();
      search.value = "";
      changed();
    }
  };
  list.addEventListener("keydown", e => {
    const at = document.activeElement, line = at.parentElement;
    if (line.parentElement !== list) return;
    // Up and down stay in one column: the rooms, or their menu buttons.
    const column = [...line.children].indexOf(at), to = { ArrowDown: line.nextElementSibling?.children[column],
      ArrowUp: line.previousElementSibling?.children[column] || search, ArrowRight: line.lastElementChild, ArrowLeft: line.firstElementChild,
      Home: list.firstElementChild.children[column], End: list.lastElementChild.children[column] }[e.key];
    if (!to) return;
    e.preventDefault();
    to.focus();
  });

  let view;
  function layout() {
    const off = collapsed && view === "rooms";
    document.documentElement.toggleAttribute("data-rooms-hidden", off);
    el("show-rooms").hidden = !off;
  }
  function collapse(on) {
    collapsed = on;
    try { localStorage.setItem(HIDDEN, on ? "hidden" : "shown"); } catch {}
    layout();
    el(on ? "show-rooms" : "hide-rooms").focus();
  }
  el("hide-rooms").onclick = () => collapse(true);
  el("show-rooms").onclick = () => collapse(false);

  return {
    get status() { return status; },
    show(next) {
      view = next;
      layout();
    },
    filter(id) {
      status = id;
      search.value = "";
      // Showing a saved list does not change the browser's saved preference.
      document.documentElement.removeAttribute("data-rooms-hidden");
      el("show-rooms").hidden = true;
    },
    // Make a room that was just opened visible in the list.
    reveal(r) {
      status = statusOf(r);
      if (!matches(r)) search.value = "";
    },
    // The rooms to list, in the given order. Also draws the tools around them.
    pick(rooms) {
      const found = rooms.filter(matches), count = id => found.filter(r => statusOf(r) === id).length;
      const filters = rooms.some(r => r.status);
      if (rooms.length && !filters) status = "open";
      tabs.hidden = !filters;
      search.hidden = rooms.length < 2 && !search.value;
      for (const b of chips) {
        const n = count(b.dataset.status);
        linkTo(b, destination(b.dataset.status), () => choose(b.dataset.status));
        b.textContent = LABELS[b.dataset.status] + (n ? " " + n : "");
        b.setAttribute("aria-pressed", String(b.dataset.status === status));
        b.setAttribute("role", "button");
      }
      const shown = found.filter(r => statusOf(r) === status);
      none.hidden = !!shown.length || !rooms.length;
      const elsewhere = Object.keys(LABELS).filter(id => id !== status && count(id));
      const query = search.value.trim();
      const text = query ? "No " + (filters ? status + " " : "") + "room matches “" + query + "”."
        : "No " + status + " rooms.";
      if (!none.hidden && none.dataset.key !== text + elsewhere) {
        none.dataset.key = text + elsewhere;
        none.replaceChildren(node("span", text), ...(query ? elsewhere.map(id => button("Show " + id, () => choose(id))) : []));
      }
      return shown;
    },
  };
}
