// The menu of one room: a short status, the way to whoever waits, and the same
// actions as Room details. The room is always the one the menu was opened for,
// never the open discussion. It shows room records and sends nothing itself.
import { button, el, node } from "./dom.js?v=48";
import { copyText, roomLink } from "./links.js?v=48";

const WORDS = { question: "Answer", request: "Review", check: "Check", paused: "Paused", stopped: "Stopped", offline: "Unavailable", invited: "Not joined yet" };
const MOST = 5;

// ctx: room(id), summary(room) for { state, lines, people, total }, actions(room)
// as [type, label] pairs, locked(), go(room id, kind, id), details(room id),
// edit(type, room id) for the named confirmation.
export function createRoomMenu(ctx) {
  const menu = el("room-menu");
  let current = null, opener = null, copied = "", key;

  function item(text, run, name, value) {
    const b = button(text, run);
    b.dataset[name] = value;
    b.setAttribute("role", "menuitem");
    b.tabIndex = -1;
    return b;
  }
  const group = (label, items) => {
    const box = node("div", null, "menu-group");
    box.setAttribute("role", "group");
    box.setAttribute("aria-label", label);
    box.append(...items);
    return box;
  };
  const items = () => [...menu.querySelectorAll("button:enabled")];

  function person(r, p) {
    const b = item("", () => {
      close();
      ctx.go(r.id, p.kind, p.id);
    }, "person", p.id);
    b.dataset.kind = p.kind;
    b.append(node("span", p.name), node("small", WORDS[p.kind]));
    return b;
  }
  async function copy(r) {
    const done = await copyText(roomLink(r.id));
    if (current !== r.id) return;
    copied = done ? "done" : "manual";
    draw();
    const field = el("room-menu-copy");
    field?.focus({ preventScroll: true });
    field?.select();
  }
  function draw() {
    if (!current) return;
    const r = ctx.room(current);
    // The room was deleted, or its row left the list, so there is no anchor.
    if (!r || !opener.isConnected) return close(true);
    const { title, state, lines, people, total } = ctx.summary(r), actions = ctx.actions(r), locked = ctx.locked();
    const next = JSON.stringify([title, state, lines, people, total, actions, locked, copied]);
    if (next === key) return;
    key = next;
    const focus = menu.contains(document.activeElement) ? { ...document.activeElement.dataset } : null;
    const head = node("div");
    head.id = "room-menu-summary";
    head.append(node("strong", title), ...[state, ...lines].map(text => node("small", text)));
    const parts = [head];
    if (total) parts.push(group("Agents and sessions", [...people.slice(0, MOST).map(p => person(r, p)), item("All agents and sessions", () => {
      close();
      ctx.go(r.id, "all");
    }, "person", "all")]));
    const link = [item(copied === "done" ? "Link copied" : "Copy link", () => copy(r), "act", "link")];
    if (copied === "manual") {
      const field = node("input");
      field.id = "room-menu-copy";
      field.readOnly = true;
      field.value = roomLink(r.id);
      field.setAttribute("aria-label", "This browser did not allow copying. Copy the link here");
      link.push(field);
    }
    parts.push(group("Room", [item("Room details", () => {
      close();
      ctx.details(r.id);
    }, "act", "details"), ...link, ...actions.map(([type, label]) => {
      const b = item(label, () => {
        close(true);
        ctx.edit(type, r.id);
      }, "act", type);
      b.disabled = locked;
      b.classList.toggle("danger", type === "room_delete");
      return b;
    })]));
    menu.replaceChildren(...parts);
    place();
    if (focus) (items().find(b => focus.act ? b.dataset.act === focus.act : b.dataset.person === focus.person) || items()[0]).focus({ preventScroll: true });
  }
  // Beside its button, and always inside the page as the content changes.
  function place() {
    const box = opener.getBoundingClientRect(), fit = (at, size, room) => Math.max(8, Math.min(at, room - size - 8)) + "px";
    menu.style.left = fit(box.right - menu.offsetWidth, menu.offsetWidth, innerWidth);
    menu.style.top = fit(box.bottom + 4, menu.offsetHeight, innerHeight);
  }
  function open(id, from) {
    const again = current === id && opener === from;
    close(again);
    if (again) return;
    current = id;
    opener = from;
    menu.hidden = false;
    menu.dataset.room = id;
    draw();
    if (!current) return;
    from.setAttribute("aria-expanded", "true");
    menu.scrollTop = 0;
    items()[0].focus({ preventScroll: true });
  }
  function close(restore) {
    if (!current) return;
    const from = opener;
    current = opener = key = null;
    copied = "";
    menu.hidden = true;
    menu.replaceChildren();
    from.setAttribute("aria-expanded", "false");
    // A row that left the list gives its focus to the top of the list.
    if (restore) (from.isConnected ? from : el("new-room")).focus({ preventScroll: true });
  }
  menu.addEventListener("keydown", e => {
    if (e.key === "Escape" || e.key === "Tab") {
      e.preventDefault();
      e.stopPropagation();
      return close(true);
    }
    const list = items(), i = list.indexOf(document.activeElement);
    const next = { ArrowDown: list[(i + 1) % list.length], ArrowUp: list.at(i < 0 ? -1 : i - 1), Home: list[0], End: list.at(-1) }[e.key];
    if (!next) return;
    e.preventDefault();
    next.focus();
  });
  const outside = e => { if (!menu.contains(e.target) && !opener?.contains(e.target)) close(); };
  for (const type of ["pointerdown", "wheel", "touchmove"]) document.addEventListener(type, outside, { passive: true });
  addEventListener("resize", () => close());

  // A button that opens the menu of one room.
  function trigger(b, id) {
    b.setAttribute("aria-haspopup", "menu");
    b.setAttribute("aria-controls", "room-menu");
    b.setAttribute("aria-expanded", "false");
    b.onclick = () => open(id(), b);
    return b;
  }
  return { trigger, draw, close };
}
