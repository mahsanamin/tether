import { createPrompts } from "./prompts.js?v=16";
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

  const machine = document.getElementById("machine");
  const command = document.getElementById("connector-command");
  const instructions = document.getElementById("instructions");
  const status = document.getElementById("setup-status");
  const copy = document.getElementById("copy-command");
  let waiting = "";
  let online = false;
  const endpoint = new URL("/ws/terminal", document.baseURI);
  endpoint.protocol = location.protocol === "https:" ? "wss:" : "ws:";
  document.getElementById("loopback").hidden =
    !/^(localhost$|127\.|\[::1\]$|0\.0\.0\.0$)/i.test(location.hostname);

  const field = id => document.getElementById(id);
  const method = field("method"), project = field("with-project");
  const form = field("machine-form");
  function invalidate() {
    waiting = "";
    command.textContent = "";
    instructions.hidden = true;
    status.textContent = "";
    copy.textContent = "Copy command";
    const ssh = method.value === "ssh";
    for (const [id, enabled] of [["ssh-options", ssh], ["project-options", project.checked]]) {
      const group = field(id);
      group.hidden = !enabled;
      for (const input of group.querySelectorAll("input")) input.disabled = !enabled;
    }
    field("where").textContent = ssh
      ? "Run from the server’s Tether checkout. Verify key-based SSH first. Install Tether and Zellij on the remote host."
      : "Run from the Tether checkout on the computer with Zellij and uv.";
  }
  form.oninput = invalidate;
  // POSIX shell literals, including an embedded apostrophe.
  const quote = value => "'" + value.replaceAll("'", "'\\''") + "'";
  const absolute = path => path.startsWith("/") && !/[\p{C}]/u.test(path);
  form.onsubmit = event => {
    event.preventDefault();
    invalidate();
    const ssh = method.value === "ssh";
    const host = field("ssh-host").value, binary = field("ssh-bin").value;
    const alias = field("project-name").value, path = field("project-path").value;
    const name = /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$/;
    if (!online) status.textContent = "Reconnect to Tether before choosing a name.";
    else if (machines.some(m => m.name === machine.value)) status.textContent = "Already connected. Choose a different name.";
    else if (!name.test(machine.value) || !/^[a-zA-Z0-9.:[\]_-]+$/.test(endpoint.host)) status.textContent = "Check the computer name and server address.";
    else if (ssh && !/^(?:[\w][\w.-]*@)?[\w][\w.-]*$/.test(host)) status.textContent = "Use an SSH alias or user@host.";
    else if (ssh && binary && !absolute(binary)) status.textContent = "Enter an absolute remote connector path.";
    else if (project.checked && (!name.test(alias) || !absolute(path))) status.textContent = "Use a short project name and an absolute folder path.";
    else {
      waiting = machine.value;
      const args = ["uv run", ssh ? "tether-ssh " + host : "tether-term", "--machine", waiting, "--url", quote(endpoint.href)];
      if (ssh && binary) args.push("--remote-bin", quote(binary));
      if (project.checked) args.push("--project", quote(alias + "=" + path));
      command.textContent = args.join(" ");
      instructions.hidden = false;
      updateSetup();
      command.scrollIntoView({block: "nearest"});
    }
  };
  copy.onclick = async () => {
    try {
      await navigator.clipboard.writeText(command.textContent);
      copy.textContent = "Copied";
    } catch {
      copy.textContent = "Select the command to copy manually";
      window.getSelection().selectAllChildren(command);
    }
  };

  function updateSetup() {
    document.getElementById("connection").textContent = !online
      ? "Connecting to Tether…" : machines.length ? `${machines.length} computer${machines.length === 1 ? "" : "s"} connected` : "Connect the computer where you run Zellij.";
    if (!waiting) return;
    const m = machines.find(m => m.name === waiting);
    if (!online) status.textContent = "Connection lost. Rechecking…";
    else if (!m) status.textContent = `Waiting for ${waiting}…`;
    else if (!m.reported) status.textContent = `${waiting} connected. Checking sessions…`;
    else if (m.error) status.textContent = `${waiting} connected. ${m.error}`;
    else if ((m.transport === "ssh") !== (method.value === "ssh")) status.textContent = "That name connected using another method.";
    else if (project.checked && !m.projects?.includes(field("project-name").value)) status.textContent = "Connected, but the requested project is missing.";
    else if (project.checked && !m.providers?.length) status.textContent = "Connected. Check the coding CLI installation on that computer.";
    else if (project.checked) status.textContent = waiting + " connected. Open Rooms to add an agent.";
    else status.textContent = m.sessions.length
      ? `${waiting} connected. Open Terminals to view a session.`
      : `${waiting} connected. In another terminal on ${waiting}, run zellij --session demo`;
  }

  // ---------- list ----------
  const panels = new Map(listEls.map(el => [el, createPrompts(el, send, (machine, session, pane) => {
    open(machine, session, pane);
    if (onPicked) onPicked();
  })]));
  const search = document.getElementById("find-session");
  const coverage = document.getElementById("input-coverage");
  search.addEventListener("input", renderList);
  function renderList() {
    const monitored = machines.filter(m => m.monitored).map(m => m.name);
    coverage.textContent = monitored.length
      ? "Git editor connections enabled on " + monitored.join(", ") + "."
      : "No connected computer has Git editor monitoring enabled.";
    search.hidden = !machines.length;
    const query = search.value.trim().toLowerCase();
    updateSetup();
    for (const el of listEls) {
      panels.get(el)(machines);
      while (el.childElementCount > 1) el.lastElementChild.remove();
      if (!machines.length) {
        const li = document.createElement("li");
        li.className = "term-none";
        li.textContent = online ? "Your sessions will appear here once a computer connects." : "Waiting for the server…";
        el.appendChild(li);
        continue;
      }
      const filter = el.id === "term-pick" && query;
      let found = 0;
      for (const m of machines) {
        const sessions = filter ? m.sessions.filter(s =>
          [m.name, s.name, ...(s.tabs || [])].some(part => part.toLowerCase().includes(query))
        ) : m.sessions;
        if (filter && !sessions.length) continue;
        found += sessions.length;
        const head = document.createElement("li");
        head.className = "term-machine";
        const name = document.createElement("span");
        name.textContent = m.name;
        const count = document.createElement("span");
        count.className = "term-count";
        count.textContent = m.error ? "Unavailable" : sessions.length + (sessions.length === 1 ? " session" : " sessions");
        head.append(name, count);
        el.appendChild(head);
        if (m.error) {
          const li = document.createElement("li");
          li.className = "term-none";
          li.textContent = m.error;
          el.appendChild(li);
          continue;
        }
        if (m.reported && !m.sessions.length) {
          const li = document.createElement("li");
          li.className = "term-none";
          li.textContent = "Start a session here with zellij --session demo.";
          el.appendChild(li);
        }
        for (const s of sessions) {
          const li = document.createElement("li");
          const button = document.createElement("button");
          button.className = "term-item";
          if (current && current.machine === m.name && current.session === s.name) {
            button.classList.add("active");
          }
          const n = document.createElement("span");
          n.className = "term-item-name";
          n.textContent = s.name;
          button.setAttribute("aria-label", `Open ${s.name} on ${m.name}`);
          const sub = document.createElement("span");
          sub.className = "term-item-sub";
          if (s.exited) {
            sub.textContent = "Exited · Open to resume";
            button.classList.add("exited");
          } else {
            const tabs = [...(s.tabs || [])];
            if (filter) tabs.sort((a, b) =>
              Number(b.toLowerCase().includes(query)) - Number(a.toLowerCase().includes(query)));
            sub.textContent = tabs.length
              ? `${tabs.join("  ·  ")}`
              : "Running";
          }
          button.append(n, sub);
          li.append(button);
          li.title = `${s.name} on ${m.name}`;
          button.addEventListener("click", () => {
            open(m.name, s.name);
            if (onPicked) onPicked();
          });
          el.appendChild(li);
        }
      }
      if (filter && !found) {
        const empty = document.createElement("li");
        empty.className = "term-none";
        empty.textContent = "No matching sessions. Try a different name.";
        el.append(empty);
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
    typeBtn.textContent = on ? "Typing on" : "Enable typing";
    typeBtn.classList.toggle("on", on);
    keysEl.hidden = !on;
    if (current) {
      noteEl.textContent = on ? "Keys go to this session" : "View only";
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
    nameEl.textContent = `${session} · ${machine}` + (pane ? " · Select pane " + pane : "");
    typeBtn.disabled = true;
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
        const monitor = /^room-[a-f0-9]{16}$/.test(current.session);
        typeBtn.disabled = monitor;
        if (monitor) noteEl.textContent = "Agent progress · view only";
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
        setTyping(false);
        typeBtn.disabled = true;
        noteEl.textContent = `Closed (${p.reason || "ended"})`;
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
    open,
    onFrame,
    setMachines(payload) {
      online = true;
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
      if (current) close(true);
      view.hidden = true;
    },
    // The socket dropped: every stream is gone on the server side.
    reset() {
      online = false;
      machines = [];
      if (current) {
        current.stream = null;
        close(false);
      }
      renderList();
    },
    reopen() {
      if (active && !document.hidden && lastOpen) open(lastOpen.machine, lastOpen.session, lastOpen.pane);
    },
  };
}
