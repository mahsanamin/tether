import { createPrompts } from "./prompts.js";
// Terminals view: lists the zellij sessions each connected machine reports, and
// opens one in the browser with xterm.js. View only until "Type" is switched on.
// tether only relays the bytes; the tether-term connector on the machine attaches.
// xterm.js and its fit addon are vendored in /vendor/xterm and load as globals.

const KEYS = [
  ["Esc", "\x1b"],
  ["Tab", "\t"],
  ["Ctrl-C", "\x03"],
  ["Ctrl-D", "\x04"],
  ["←", "\x1b[D"],
  ["↑", "\x1b[A"],
  ["↓", "\x1b[B"],
  ["→", "\x1b[C"],
];

function b64ToBytes(b64) {
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

export function createTerminals({ send, setTitle, onPicked }) {
  const listEls = [
    document.getElementById("term-list"),
    document.getElementById("term-pick"),
  ].filter(Boolean);
  const view = document.getElementById("term-view");
  const emptyEl = document.getElementById("term-empty");
  const openEl = document.getElementById("term-open");
  const nameEl = document.getElementById("term-name");
  const noteEl = document.getElementById("term-note");
  const screenEl = document.getElementById("term-screen");
  const typeBtn = document.getElementById("term-type");
  const closeBtn = document.getElementById("term-close");
  const keysEl = document.getElementById("term-keys");

  let machines = [];
  let active = false; // is the Terminals view showing
  let current = null; // {machine, session, stream|null}
  let lastOpen = null; // reopened when the page comes back to the front
  let typing = false;
  let term = null;
  let fit = null;
  let lastSize = "";
  let resizeTimer = null;

  // ---------- list ----------
  const panels = new Map(listEls.map(el => [el, createPrompts(el, send, (machine, session, pane) => {
    open(machine, session, pane);
    if (onPicked) onPicked();
  })]));
  function renderList() {
    for (const el of listEls) {
      panels.get(el)(machines);
      while (el.childElementCount > 1) el.lastElementChild.remove();
      if (!machines.length) {
        const li = document.createElement("li");
        li.className = "term-none";
        li.textContent = "No machines connected yet.";
        el.appendChild(li);
        continue;
      }
      for (const m of machines) {
        const head = document.createElement("li");
        head.className = "term-machine";
        const name = document.createElement("span");
        name.textContent = m.name;
        const count = document.createElement("span");
        count.className = "term-count";
        count.textContent = m.error ? "" : String(m.sessions.length);
        head.append(name, count);
        el.appendChild(head);
        if (m.error) {
          const li = document.createElement("li");
          li.className = "term-none";
          li.textContent = m.error;
          el.appendChild(li);
          continue;
        }
        if (!m.sessions.length) {
          const li = document.createElement("li");
          li.className = "term-none";
          li.textContent = "No zellij sessions running.";
          el.appendChild(li);
        }
        for (const s of m.sessions) {
          const li = document.createElement("li");
          li.className = "term-item";
          if (current && current.machine === m.name && current.session === s.name) {
            li.classList.add("active");
          }
          const n = document.createElement("span");
          n.className = "term-item-name";
          n.textContent = s.name;
          const sub = document.createElement("span");
          sub.className = "term-item-sub";
          if (s.exited) {
            sub.textContent = "exited, opening it brings it back";
          } else {
            const tabs = s.tabs || [];
            sub.textContent = tabs.length
              ? `${tabs.length} tab${tabs.length === 1 ? "" : "s"}: ${tabs.join(", ")}`
              : "running";
          }
          li.append(n, sub);
          li.title = `${s.name} on ${m.name}`;
          li.addEventListener("click", () => {
            open(m.name, s.name);
            if (onPicked) onPicked();
          });
          el.appendChild(li);
        }
      }
    }
  }

  // ---------- terminal ----------
  function ensureTerm() {
    if (term) return;
    const phone = window.matchMedia("(max-width: 720px)").matches;
    term = new window.Terminal({
      fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace',
      fontSize: phone ? 12 : 13,
      cursorBlink: true,
      disableStdin: true,
      scrollback: 2000,
      theme: { background: "#0b0d11", foreground: "#e6e8ec" },
    });
    fit = new window.FitAddon.FitAddon();
    term.loadAddon(fit);
    term.open(screenEl);
    term.onData((data) => {
      if (typing && current && current.stream) {
        send("term_input", { stream: current.stream, data });
      }
    });
    new ResizeObserver(() => {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(refit, 120);
    }).observe(screenEl);
  }

  function refit() {
    if (!term || !active || openEl.hidden) return;
    try {
      fit.fit();
    } catch (_) {
      return;
    }
    const size = `${term.rows}x${term.cols}`;
    if (size !== lastSize && current && current.stream) {
      send("term_resize", { stream: current.stream, rows: term.rows, cols: term.cols });
    }
    lastSize = size;
  }

  function setTyping(on) {
    typing = on;
    typeBtn.setAttribute("aria-pressed", String(on));
    typeBtn.textContent = on ? "Typing on" : "Type";
    typeBtn.classList.toggle("on", on);
    keysEl.hidden = !on;
    if (current) {
      noteEl.textContent = `on ${current.machine}, ${on ? "typing goes to the session" : "view only"}`;
    }
    if (term) term.options.disableStdin = !on;
    if (current && current.stream) {
      send("term_typing", { stream: current.stream, on });
    }
    if (on && term) term.focus();
    setTimeout(refit, 0);
  }

  function showOpen(isOpen) {
    emptyEl.hidden = isOpen;
    openEl.hidden = !isOpen;
  }

  function open(machine, session, pane) {
    if (current && current.stream) send("term_close", { stream: current.stream });
    current = { machine, session, stream: null };
    lastOpen = { machine, session, pane };
    showOpen(true);
    ensureTerm();
    term.reset();
    setTyping(false);
    nameEl.textContent = pane ? session + " · Select pane " + pane : session;
    noteEl.textContent = `on ${machine}, view only`;
    setTitle(`${session} on ${machine}`);
    fit.fit();
    lastSize = `${term.rows}x${term.cols}`;
    send("term_open", { machine, session, rows: term.rows, cols: term.cols });
    renderList();
  }

  function close(forget) {
    if (current && current.stream) send("term_close", { stream: current.stream });
    current = null;
    if (forget) lastOpen = null;
    if (typing) setTyping(false);
    showOpen(false);
    if (active) setTitle("Terminals");
    renderList();
  }

  // ---------- frames from the server ----------
  function onFrame(f) {
    const p = f.payload || {};
    if (f.type === "term_machines") {
      machines = p.machines || [];
      renderList();
    } else if (f.type === "term_opened") {
      if (current && !current.stream && current.machine === p.machine && current.session === p.session) {
        current.stream = p.stream;
      } else {
        send("term_close", { stream: p.stream }); // a stale open: let it go
      }
    } else if (f.type === "term_output") {
      if (term && current && current.stream === p.stream) {
        term.write(b64ToBytes(p.data));
      }
    } else if (f.type === "term_closed") {
      if (current && current.stream === p.stream) {
        current.stream = null;
        noteEl.textContent = `on ${current.machine}, closed (${p.reason || "ended"})`;
        if (typing) setTyping(false);
      }
    } else if (f.type === "term_error") {
      noteEl.textContent = p.message || "Could not open that session.";
    }
  }

  // ---------- controls ----------
  typeBtn.addEventListener("click", () => setTyping(!typing));
  closeBtn.addEventListener("click", () => close(true));
  for (const [label, seq] of KEYS) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = label;
    b.addEventListener("click", () => {
      if (typing && current && current.stream) {
        send("term_input", { stream: current.stream, data: seq });
      }
      if (term) term.focus();
    });
    keysEl.appendChild(b);
  }

  // A phone that leaves the app would keep the desk view shrunk, so detach while
  // the page is hidden and reopen the same session when it comes back.
  document.addEventListener("visibilitychange", () => {
    if (!active) return;
    if (document.hidden) {
      if (current) close(false);
    } else if (lastOpen && !current) {
      open(lastOpen.machine, lastOpen.session, lastOpen.pane);
    }
  });

  return {
    onFrame,
    setMachines(payload) {
      machines = (payload && payload.machines) || [];
      renderList();
    },
    show() {
      active = true;
      view.hidden = false;
      setTitle(current ? `${current.session} on ${current.machine}` : "Terminals");
      send("term_list", {});
      setTimeout(refit, 0);
    },
    hide() {
      active = false;
      // Leaving the view detaches, so other screens get their full size back.
      if (current) close(false);
      view.hidden = true;
    },
    // The socket dropped: every stream is gone on the server side.
    reset() {
      if (current) current.stream = null;
      machines = [];
      renderList();
    },
    reopen() {
      if (active && lastOpen) open(lastOpen.machine, lastOpen.session, lastOpen.pane);
    },
  };
}
