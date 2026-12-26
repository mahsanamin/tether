// Finding a session and remembering choices in this browser.
import { button, el, node } from "./dom.js?v=69";
import { linkTo } from "./links.js?v=69";

// Every word must appear somewhere, in any order and in any part.
export function matches(query, parts) {
  const text = parts.map(p => p.toLowerCase());
  return query.toLowerCase().split(/\s+/).filter(Boolean).every(word => text.some(p => p.includes(word)));
}

function moveAlong(e) {
  if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
  e.preventDefault();
  const items = [...e.currentTarget.children], i = items.indexOf(e.target);
  const next = e.key === "Home" ? items[0] : e.key === "End" ? items.at(-1)
    : items[(i + (e.key === "ArrowRight" ? 1 : -1) + items.length) % items.length];
  next?.focus();
}

// Only the picker uses the saved computer. A link can show another computer
// and page without changing the preference or opening a session.
export function createSessionBrowser({ stars, change, redraw }) {
  const key = "tether-session-machine", size = 8;
  const strip = el("session-machines"), pages = el("session-pages");
  const previous = el("session-previous"), next = el("session-next");
  let preferred, scope, drawn, page = 0;
  try { preferred = localStorage.getItem(key); } catch {}
  function remember(name) {
    preferred = name;
    try { localStorage.setItem(key, name); } catch {}
  }
  strip.onkeydown = moveAlong;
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
    const active = strip.querySelector('[aria-pressed="true"]');
    if (active) strip.scrollLeft = active.offsetLeft - (strip.clientWidth - active.offsetWidth) / 2;
  }
  new ResizeObserver(reveal).observe(strip);

  function switches(machines, selected) {
    const choices = machines.map(m => [m.name, m.error ? "Unavailable" : m.reported === false ? "Checking" : m.sessions.length]);
    const stamp = JSON.stringify([choices, selected]);
    if (stamp === drawn) return;
    drawn = stamp;
    const focus = strip.contains(document.activeElement) && document.activeElement.dataset.machine;
    strip.replaceChildren(...choices.map(([name, count]) => {
      const b = button("", () => {
        remember(name);
        change();
      }, "term-btn");
      b.dataset.machine = name;
      b.setAttribute("aria-pressed", String(name === selected));
      b.title = name + " · " + count + (typeof count === "number" ? (count === 1 ? " session" : " sessions") : "");
      b.setAttribute("aria-label", b.title);
      b.append(node("span", name), node("small", count));
      return b;
    }));
    const active = strip.querySelector('[aria-pressed="true"]');
    if (focus) ([...strip.children].find(b => b.dataset.machine === focus) || active)?.focus({ preventScroll: true });
    reveal();
  }

  function pick(machines, query, onlyStars, link) {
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
    strip.hidden = global || !selected;
    if (!strip.hidden) switches(machines, selected.name);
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

// Starred sessions, as exact computer and name pairs, kept in this browser.
export function createStars(changed) {
  const KEY = "tether-starred", MAX = 200;
  let pairs = [];
  function read() {
    try {
      const saved = JSON.parse(localStorage.getItem(KEY));
      pairs = (Array.isArray(saved) ? saved : []).filter(p => typeof p?.[0] === "string" && typeof p[1] === "string").slice(0, MAX);
    } catch { pairs = []; }
  }
  read();
  addEventListener("storage", e => {
    if (e.key !== KEY && e.key !== null) return;
    read();
    changed();
  });
  const has = (machine, session) => pairs.some(p => p[0] === machine && p[1] === session);
  return {
    has,
    list: () => pairs.map(([machine, session]) => ({ machine, session })),
    toggle(machine, session) {
      pairs = has(machine, session) ? pairs.filter(p => p[0] !== machine || p[1] !== session)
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
export function createRecents({ available, current, choose, destination }) {
  const key = "tether-recent-terminals", limit = 6;
  const strip = el("term-recents"), list = el("recent-sessions");
  let pairs = [], drawn;
  const same = (pair, machine, session) => pair[0] === machine && pair[1] === session;
  function read() {
    pairs = [];
    try {
      const saved = JSON.parse(localStorage.getItem(key));
      if (!Array.isArray(saved)) return;
      for (const pair of saved) {
        if (!Array.isArray(pair) || pair.length !== 2 || !pair.every(s => typeof s === "string" && s)) continue;
        if (!pairs.some(p => same(p, ...pair))) pairs.push(pair);
        if (pairs.length === limit) break;
      }
    } catch {}
  }
  function draw() {
    const t = current();
    const targets = pairs.filter(p => !same(p, t?.machine, t?.session) && available(...p));
    const stamp = JSON.stringify(targets.map(pair => destination(...pair)));
    if (drawn === stamp) return;
    drawn = stamp;
    strip.hidden = !targets.length;
    const focused = list.contains(document.activeElement) && document.activeElement.getAttribute("aria-label");
    list.replaceChildren(...targets.map(([machine, session]) => {
      const b = linkTo(node("a"), destination(machine, session), () => {
        if (b.isConnected && available(machine, session)) choose(machine, session);
      });
      b.title = session + " on " + machine;
      b.setAttribute("aria-label", "Switch to " + b.title);
      b.append(node("span", session), node("small", machine));
      return b;
    }));
    list.scrollLeft = 0;
    if (focused) [...list.children].find(b => b.getAttribute("aria-label") === focused)?.focus();
  }
  list.onkeydown = e => {
    if (e.key === " " && e.target.matches("a")) {
      e.preventDefault();
      e.target.click();
      return;
    }
    moveAlong(e);
  };
  read();
  addEventListener("storage", e => {
    if (e.key !== key && e.key !== null) return;
    read();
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
      save([[machine, session], ...pairs.filter(p => !same(p, machine, session))]);
    },
    forget(machine, session) {
      if (pairs.some(p => same(p, machine, session))) save(pairs.filter(p => !same(p, machine, session)));
    },
  };
}
