// Finding a session and remembering choices in this browser.
import { button, el, node } from "./dom.js?v=100";
import { itemKey, linkTo } from "./links.js?v=100";

// Every word must appear somewhere, in any order and in any part.
export function matches(query, parts) {
  const text = parts.map(p => p.toLowerCase());
  return query.toLowerCase().split(/\s+/).filter(Boolean).every(word => text.some(p => p.includes(word)));
}

function moveAlong(e, items = [...e.currentTarget.children]) {
  if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"].includes(e.key)) return;
  e.preventDefault();
  const i = items.indexOf(e.target);
  const next = e.key === "Home" ? items[0] : e.key === "End" ? items.at(-1)
    : items[(i + (["ArrowRight", "ArrowDown"].includes(e.key) ? 1 : -1) + items.length) % items.length];
  next?.focus();
}

function computerLink(link, name, pair, go) {
  const to = { view: "machines", machine: itemKey("machine", name, pair) };
  link.title = "View " + name + " in Machines";
  link.setAttribute("aria-label", link.title);
  return linkTo(link, to, () => go(to));
}

export function showStar(button, on, machine, session) {
  button.textContent = on ? "★" : "☆";
  button.title = on ? "Starred. Shown first." : "Star to show it first";
  button.setAttribute("aria-pressed", String(on));
  button.setAttribute("aria-label", "Star " + session + " on " + machine);
}

// Only the picker uses the saved computer. A link can show another computer
// and page without changing the preference or opening a session.
export function createSessionBrowser({ stars, change, redraw, go }) {
  const key = "tether-session-machine", size = 8;
  const strip = el("session-machines"), pages = el("session-pages");
  const computers = el("term-computers"), summary = el("session-scope");
  const phone = matchMedia("(max-width: 720px)");
  const previous = el("session-previous"), next = el("session-next");
  let preferred, scope, drawn, page = 0;
  try { preferred = localStorage.getItem(key); } catch {}
  function remember(name) {
    preferred = name;
    try { localStorage.setItem(key, name); } catch {}
  }
  strip.onkeydown = e => {
    if (e.target.matches("button")) moveAlong(e, [...strip.querySelectorAll("button")]);
  };
  phone.addEventListener("change", redraw);
  el("session-clear").onclick = () => change();
  function turn(delta) {
    page += delta;
    redraw();
    if (previous.disabled || next.disabled) (previous.disabled ? next : previous).focus({ preventScroll: true });
  }
  previous.onclick = () => turn(-1);
  next.onclick = () => turn(1);

  // A welcome can draw the strip while another view is still on screen.
  function reveal() {
    const row = strip.querySelector('[aria-pressed="true"]')?.parentElement;
    if (!row) return;
    if (computers.contains(strip)) {
      if (row.offsetTop < strip.scrollTop || row.offsetTop + row.offsetHeight > strip.scrollTop + strip.clientHeight) {
        strip.scrollTop = row.offsetTop - (strip.clientHeight - row.offsetHeight) / 2;
      }
    } else strip.scrollLeft = row.offsetLeft - (strip.clientWidth - row.offsetWidth) / 2;
  }
  new ResizeObserver(reveal).observe(strip);

  // Computer selection belongs to Sessions. Phones browse above the list.
  function switches(machines, selected, global, viewing) {
    // With a terminal open the list is hidden, so phones switch from the menu.
    const inline = phone.matches && !viewing;
    if (inline && computers.contains(strip)) summary.after(strip);
    if (!inline && !computers.contains(strip)) computers.append(strip);
    computers.hidden = inline || !machines.length;
    strip.hidden = !machines.length || (inline && global);
    summary.hidden = inline || global || !selected;
    const choices = machines.map(m => [m.name, m.pair_id, m.error ? "Unavailable" : m.reported === false ? "Checking" : m.sessions.length]);
    const chosen = !global && selected?.name;
    const stamp = JSON.stringify([choices, chosen, global]);
    if (stamp === drawn) return;
    drawn = stamp;
    const focus = strip.contains(document.activeElement) && document.activeElement;
    strip.replaceChildren(...choices.map(([name, pair, count]) => {
      const row = node("div", null, "term-machine");
      const b = button("", () => {
        if (!b.isConnected || strip.hidden) return;
        remember(name);
        change();
      }, "term-btn");
      b.dataset.machine = name;
      b.setAttribute("aria-pressed", String(name === chosen));
      const label = name + " · " + count + (typeof count === "number" ? (count === 1 ? " session" : " sessions") : "");
      if (name === chosen) summary.textContent = summary.title = label;
      b.title = "Browse sessions on " + label;
      b.setAttribute("aria-label", b.title);
      b.append(node("span", name), node("small", count));
      row.append(b, computerLink(node("a", "↗"), name, pair, go));
      return row;
    }));
    const active = strip.querySelector('[aria-pressed="true"]');
    if (focus) {
      const match = [...strip.querySelectorAll("button,a")].find(b =>
        focus.href ? b.href === focus.href : b.dataset.machine === focus.dataset.machine);
      (match || active)?.focus({ preventScroll: true });
    }
    reveal();
  }

  function pick(machines, query, onlyStars, link, viewing) {
    const global = !!query || onlyStars;
    const selected = link?.m || machines.find(m => m.name === preferred)
      || machines.find(m => !m.error && m.sessions.length) || machines[0];
    const rows = [];
    for (const m of machines) {
      if ((!global && m !== selected) || m.error || m.reported === false) continue;
      for (const s of m.sessions) {
        const starred = stars.has(m.name, s.name);
        if (onlyStars && !starred) continue;
        if (query && !matches(query, [m.name, s.name, ...(s.tabs || [])])) continue;
        rows.push({ m, s, starred });
      }
    }
    rows.sort((a, b) => Number(b.starred) - Number(a.starred));
    for (const saved of stars.list()) {
      if (!global && selected && saved.machine !== selected.name) continue;
      if (!matches(query, [saved.machine, saved.session])) continue;
      const m = machines.find(m => m.name === saved.machine);
      if (!m || m.error || m.reported === false || !m.sessions.some(s => s.name === saved.session)) rows.push({ saved });
    }

    const current = JSON.stringify([global ? null : selected?.name, query, onlyStars, link?.s.name]);
    if (current !== scope) {
      scope = current;
      page = link && !global ? Math.floor(rows.findIndex(row => row.s === link.s) / size) : 0;
    }
    const total = rows.length;
    page = Math.max(0, Math.min(page, Math.ceil(total / size) - 1));
    const start = page * size, end = Math.min(start + size, total);
    el("session-navigation").hidden = !global && !selected && total <= size;
    switches(machines, selected, global, viewing);
    el("session-results").hidden = !global;
    if (global) el("session-matches").textContent = "All computers · " + total + (total === 1 ? " result" : " results");
    pages.hidden = total <= size;
    previous.disabled = !start;
    next.disabled = end === total;
    if (!pages.hidden) el("session-range").textContent = (start + 1) + "-" + end + " of " + total;
    return { selected, global, rows: rows.slice(start, end) };
  }
  return { remember, pick, get preferred() { return preferred; } };
}

// To run on the computer that has the session. The name is one literal shell
// word after --, so it is never read as an option or a subcommand. A name that
// cannot be typed safely gets no command.
export function attachCommand(session) {
  if (!session || /[\p{C}\p{Zl}\p{Zp}]/u.test(session)) return "";
  return "zellij attach -- '" + session.replaceAll("'", "'\\''") + "'";
}

// Both lists identify a session by its exact computer and name.
const samePair = (pair, machine, session) => pair[0] === machine && pair[1] === session;
function readPairs(key, limit) {
  const pairs = [];
  try {
    const saved = JSON.parse(localStorage.getItem(key));
    if (!Array.isArray(saved)) return pairs;
    for (const pair of saved) {
      if (!Array.isArray(pair) || pair.length !== 2 || !pair.every(s => typeof s === "string" && s)) continue;
      if (!pairs.some(p => samePair(p, ...pair))) pairs.push(pair);
      if (pairs.length === limit) break;
    }
  } catch {}
  return pairs;
}

export function createStars(changed) {
  const KEY = "tether-starred", MAX = 200;
  let pairs = readPairs(KEY, MAX);
  addEventListener("storage", e => {
    if (e.key !== KEY && e.key !== null) return;
    pairs = readPairs(KEY, MAX);
    changed();
  });
  const has = (machine, session) => pairs.some(p => samePair(p, machine, session));
  return {
    has,
    list: () => pairs.map(([machine, session]) => ({ machine, session })),
    toggle(machine, session) {
      pairs = has(machine, session) ? pairs.filter(p => !samePair(p, machine, session))
        : [...pairs, [machine, session]].slice(-MAX);
      try { localStorage.setItem(KEY, JSON.stringify(pairs)); } catch {}
      changed();
    },
  };
}

// Only a change made here can also opt in to the session on screen.
export function createTypingDefault(changed) {
  const key = "tether-start-typing", input = el("start-typing");
  function saved() {
    try { return !input.disabled && localStorage.getItem(key) === "true"; }
    catch { return false; }
  }
  input.checked = saved();
  addEventListener("storage", e => {
    if (e.key !== key && e.key !== null) return;
    input.checked = saved();
    changed(input.checked && e.newValue === "true", false);
  });
  input.onchange = () => {
    try {
      if (input.checked) localStorage.setItem(key, "true");
      else localStorage.removeItem(key);
    } catch {
      input.checked = false;
      input.disabled = true;
      el("typing-scope").textContent = "Could not save this setting. Typing starts off.";
    }
    changed(input.checked, true);
  };
  // A background page can receive its storage event after the new stream.
  return () => input.checked && saved();
}

// Only names are saved. Check the live list again at the point of selection.
export function createShortcuts({ stars, available, current, machines, choose, destination, go, onPicked }) {
  const key = "tether-recent-terminals", limit = 6;
  const strip = el("term-recents"), list = el("recent-sessions");
  const starred = el("term-starred"), star = el("focus-star");
  const drawn = new Map();
  let pairs = readPairs(key, limit);
  // Names are saved, so an unavailable entry stays in its place without a link.
  function links(box, targets) {
    const t = current();
    const items = targets.map(([machine, session]) => {
      const m = machines().find(m => m.name === machine);
      const ready = available(machine, session);
      return [machine, session, ready ? destination(machine, session) : null,
        ready ? "" : !m ? "Computer offline" : m.sessions.some(s => s.name === session && !s.exited) ? "Not available" : "Not running",
        box === list && stars.has(machine, session), t?.machine === machine && t.session === session];
    });
    const stamp = JSON.stringify(items);
    if (drawn.get(box) === stamp) return;
    drawn.set(box, stamp);
    const focused = box.contains(document.activeElement) && document.activeElement.title;
    box.replaceChildren(...items.map(([machine, session, to, state, pinned, here]) => {
      // The current session is already on screen. Never open it again from
      // here: a prompt inspection must not become an ordinary selection.
      const b = to ? linkTo(node("a"), to, () => {
        const now = current();
        if (now?.machine === machine && now.session === session) return onPicked();
        if (b.isConnected && available(machine, session) && destination(machine, session).session === to.session) choose(machine, session);
      }) : node("span", null, "term-shortcut-off");
      b.title = session + " on " + machine;
      if (to) b.setAttribute("aria-label", (box === list ? "Switch to " : "Open ") + b.title);
      if (here) b.setAttribute("aria-current", "true");
      if (pinned) {
        b.setAttribute("data-starred", "");
        b.setAttribute("aria-description", "Starred");
      }
      b.append(node("span", session), node("small", state ? machine + " · " + state : machine));
      return b;
    }));
    if (box === list) box.scrollLeft = 0;
    if (focused) [...box.children].find(b => b.title === focused)?.focus({ preventScroll: true });
  }
  star.onclick = () => {
    const t = current();
    if (t && available(t.machine, t.session)) stars.toggle(t.machine, t.session);
  };
  el("browse-sessions").onclick = () => {
    if (!current()) return;
    onPicked();
    el("term-close").click();
  };
  // Only explicit stars go in the sidebar, in the order they were added.
  function draw() {
    const t = current();
    const targets = pairs.filter(p => !samePair(p, t?.machine, t?.session) && available(...p));
    strip.hidden = !targets.length;
    links(list, targets);
    star.hidden = !t || !available(t.machine, t.session);
    if (!star.hidden) showStar(star, stars.has(t.machine, t.session), t.machine, t.session);
    const saved = stars.list();
    starred.hidden = !saved.length;
    links(starred.querySelector("div"), saved.map(({ machine, session }) => [machine, session]));
    el("term-first").hidden = !!saved.length;
    el("term-first").querySelector("button").hidden = !!t;
    el("term-all").hidden = !t;
  }
  function navigate(e) {
    if (e.key === " " && e.target.matches("a")) {
      e.preventDefault();
      e.target.click();
      return;
    }
    moveAlong(e);
  }
  for (const box of [list, starred.querySelector("div")]) box.onkeydown = navigate;
  addEventListener("storage", e => {
    if (e.key !== key && e.key !== null) return;
    pairs = readPairs(key, limit);
    draw();
  });
  function save(next) {
    pairs = next.slice(0, limit);
    try { localStorage.setItem(key, JSON.stringify(pairs)); } catch {}
    draw();
  }
  return {
    draw,
    remember(machine, session) {
      save([[machine, session], ...pairs.filter(p => !samePair(p, machine, session))]);
    },
    forget(machine, session) {
      if (pairs.some(p => samePair(p, machine, session))) save(pairs.filter(p => !samePair(p, machine, session)));
    },
  };
}
