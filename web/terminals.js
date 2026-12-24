import { createPrompts } from "./prompts.js?v=31";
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

export function createTerminals({ send, setTitle, onPicked, navigate, openLive, place, isProgress }) {
  const listEls = [
    document.getElementById("term-list"),
    document.getElementById("term-pick"),
  ].filter(Boolean);
  const view = document.getElementById("term-view");
  const emptyEl = document.getElementById("term-empty");
  const openEl = document.getElementById("term-open");
  const dock = document.getElementById("room-terminals");
  const nameEl = document.getElementById("term-name");
  const noteEl = document.getElementById("term-note");
  const screenEl = document.getElementById("term-screen");
  const typeBtn = document.getElementById("term-type");
  const closeBtn = document.getElementById("term-close");
  const keysEl = document.getElementById("term-keys");

  let machines = [];
  let active = false; // is the Terminals view showing
  let current = null; // one attachment, shared by Rooms and Terminals
  let opening = null; // a term_open waiting for its stream id or error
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
  const method = field("method"), project = field("with-project"), allow = field("with-create");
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
    field("create-options").hidden = !allow.checked;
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
      if (allow.checked) args.push("--allow-new-terminals");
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
    else if (allow.checked && !m.create) status.textContent = "Connected, but new terminals are off. Check the option and Zellij on that computer.";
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
    drawCreate();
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
          li.textContent = m.create ? "No sessions yet. Choose New terminal to start one."
            : "Start a session here with zellij --session demo.";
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

  // ---------- new terminal ----------
  // One request at a time. It is never sent again by itself: after a lost
  // answer the session may exist, so the user checks the list first.
  const dialog = field("create-dialog"), choice = field("create-machine");
  const createStatus = field("create-status"), createNotice = field("create-notice");
  let creating = null; // {request, machine, place, current, timer}
  let outcome = ""; // why the last try in this dialog did not open a session
  let unsure = false; // that session may exist, so this dialog offers no retry
  let picked = ""; // the chosen computer, kept to notice when it leaves

  function drawCreate() {
    if (!dialog.open) return;
    const offered = machines.filter(m => m.create && !m.error);
    const none = !creating && !unsure && !offered.length;
    field("create-fields").hidden = none || unsure;
    field("create-none").hidden = !none;
    field("create-setup").hidden = !none || !online;
    field("create-submit").hidden = none || unsure;
    field("create-none-title").textContent = !online ? "Offline. Reconnecting…"
      : machines.length ? "No connected computer allows new terminals." : "No computers connected.";
    field("create-none-text").textContent = !online ? "You can create a terminal once Tether is connected."
      : machines.length ? "Under Machines, build a command with Allow new terminals selected, then restart the connector on that computer with it. Your current sessions still open from Terminals."
      : "Connect a computer under Machines and select Allow new terminals.";
    // Never move a choice to another computer. With one offer, it is the default.
    if (!creating && !unsure && online) {
      const names = offered.map(m => m.name);
      if (picked && !names.includes(picked)) {
        outcome = picked + " is no longer available. Choose a computer.";
        picked = "";
      } else if (!picked && names.length === 1 && !outcome) picked = names[0];
      choice.replaceChildren(new Option("Choose a computer", ""),
        ...offered.map(m => new Option(m.name + (m.transport === "ssh" ? " · SSH" : " · local"), m.name)));
      choice.value = picked;
    }
    choice.disabled = !!creating;
    field("create-submit").disabled = !!creating || !online || !picked;
    field("create-submit").textContent = creating ? "Creating…" : "Create terminal";
    field("create-cancel").textContent = creating || unsure ? "Close" : "Cancel";
    createStatus.textContent = creating ? `Waiting for ${creating.machine}…` : none ? "" : outcome;
  }
  function showCreate() {
    if (dialog.open) return;
    if (!creating) {
      outcome = picked = "";
      unsure = false;
    }
    clearNotice();
    dialog.showModal();
    drawCreate();
  }
  function clearNotice() {
    createNotice.replaceChildren();
    createNotice.hidden = true;
  }
  function notify(text, target, origin) {
    clearNotice();
    const label = document.createElement("span");
    label.textContent = text;
    createNotice.append(label);
    const action = (name, click) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "term-btn";
      b.textContent = name;
      b.addEventListener("click", () => {
        clearNotice();
        if (click) click();
      });
      createNotice.append(b);
    };
    if (target) action("Open", () => openLive(target.machine, target.session, null, origin));
    action("Dismiss");
    createNotice.hidden = false;
  }
  function endCreate() {
    clearTimeout(creating.timer);
    const done = creating;
    creating = null;
    return done;
  }
  function createFailed(text, maybe) {
    endCreate();
    outcome = text;
    unsure = maybe;
    if (dialog.open) drawCreate();
    else notify(text);
  }
  function lostCreate() {
    const where = creating.machine;
    createFailed(`Not confirmed. A new terminal may exist on ${where}. Check the session list before you try again.`, true);
  }
  function created(p) {
    const done = endCreate();
    // Open only if the user is still waiting in the same place.
    const here = dialog.open && !document.hidden && done.current === current && done.place === place();
    if (dialog.open) dialog.close();
    if (here) openLive(p.machine, p.session, null, done.place);
    else notify(`${p.session} is ready on ${p.machine}.`, p, done.place);
  }
  field("create-form").addEventListener("submit", event => {
    event.preventDefault();
    if (creating || !online || !picked) return;
    outcome = "";
    const request = Array.from(crypto.getRandomValues(new Uint8Array(16)),
      v => v.toString(16).padStart(2, "0")).join("");
    // The server answers within 30 seconds. This covers a lost answer.
    creating = { request, machine: picked, place: place(), current, timer: setTimeout(lostCreate, 40000) };
    if (!send("term_create", { machine: picked, request })) createFailed("Offline. Nothing was sent.", false);
    drawCreate();
  });
  choice.addEventListener("change", () => {
    picked = choice.value;
    outcome = "";
    drawCreate();
  });
  field("create-cancel").addEventListener("click", () => dialog.close());
  field("create-setup").addEventListener("click", () => {
    dialog.close();
    navigate("machines");
  });
  field("new-terminal").addEventListener("click", showCreate);
  field("room-new-terminal").addEventListener("click", showCreate);

  // ---------- terminal ----------
  function sendInput(data) {
    if (typing && current?.stream && !current.progress) {
      send("term_input", { stream: current.stream, data });
    }
  }

  function startTerm(owner) {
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
    term.onData(data => { if (current === owner) sendInput(data); });
  }
  new ResizeObserver(() => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(refit, 120);
  }).observe(screenEl);

  function refit() {
    if (!term || openEl.hidden) return;
    try {
      fit.fit();
    } catch (_) {
      return;
    }
    const size = `${term.rows}x${term.cols}`;
    if (size !== lastSize && current && current.stream) {
      send("term_resize", { stream: current.stream, rows: term.rows, cols: term.cols });
      lastSize = size;
    }
  }

  function setTyping(on) {
    if (on && (!current?.stream || current.progress)) return;
    typing = on;
    typeBtn.setAttribute("aria-pressed", String(on));
    typeBtn.textContent = on ? "Typing on" : "Enable typing";
    typeBtn.classList.toggle("on", on);
    keysEl.hidden = !on;
    if (current) {
      const label = current.roomTab?.label || (current.progress ? "Agent progress" : "");
      noteEl.textContent = [label, on ? "Keys go to this session" : "View only"].filter(Boolean).join(" · ");
    }
    if (term) term.options.disableStdin = !on;
    if (current?.stream && !current.progress) {
      send("term_typing", { stream: current.stream, on });
    }
    if (on && term) term.focus();
    setTimeout(refit, 0);
  }

  // term_error carries no target. Wait for the previous reply before opening
  // the latest choice, even if the user switched back to the same name.
  function requestOpen() {
    if (opening || !current || current.stream) return;
    const { machine, session } = current;
    if (send("term_open", { machine, session, rows: term.rows, cols: term.cols })) {
      opening = current;
      lastSize = `${term.rows}x${term.cols}`;
    } else noteEl.textContent = "Offline. Reconnecting…";
  }

  function open(machine, session, pane, roomTab) {
    release();
    const progress = roomTab?.progress || isProgress(machine, session);
    current = { machine, session, roomTab, progress, stream: null };
    lastOpen = { machine, session, pane, roomTab };
    (roomTab ? dock : view).append(openEl);
    emptyEl.hidden = !roomTab;
    openEl.hidden = false;
    nameEl.textContent = [session, machine, pane && "Select pane " + pane].filter(Boolean).join(" · ");
    typeBtn.hidden = progress;
    typeBtn.disabled = true;
    startTerm(current);
    setTyping(false);
    setTitle(`${session} on ${machine}`);
    fit.fit();
    requestOpen();
    renderList();
  }

  function release() {
    if (current?.stream) send("term_close", { stream: current.stream });
    current = null;
    if (typing) setTyping(false);
    // xterm writes asynchronously. Never paint queued output into another tab.
    if (term) {
      const old = term;
      old.element.remove();
      // xterm schedules its first viewport measurement when it opens.
      setTimeout(() => old.dispose(), 0);
    }
    term = fit = null;
  }

  function close(forget = true) {
    release();
    if (forget) lastOpen = null;
    openEl.hidden = true;
    emptyEl.hidden = false;
    view.append(openEl);
    if (active) setTitle("Terminals");
    renderList();
  }

  function reopen(room = false) {
    if (!online || document.hidden || current || !lastOpen) return;
    const { machine, session, pane, roomTab } = lastOpen;
    if (roomTab ? room : active) open(machine, session, pane, roomTab);
  }

  // ---------- frames from the server ----------
  function onFrame(f) {
    const p = f.payload || {};
    if (f.type === "term_machines") {
      machines = p.machines || [];
      renderList();
    } else if (f.type === "term_created" || f.type === "term_create_failed") {
      // Only the answer to the request this page is waiting for counts.
      if (!creating || creating.request !== p.request || creating.machine !== p.machine) return;
      if (f.type === "term_created") created(p);
      else createFailed(p.message || "Could not create a terminal.", p.code === "unconfirmed");
    } else if (f.type === "term_opened") {
      if (!opening || opening.machine !== p.machine || opening.session !== p.session) {
        send("term_close", { stream: p.stream });
        return;
      }
      const wanted = current === opening;
      opening = null;
      if (!wanted) {
        send("term_close", { stream: p.stream });
        return requestOpen();
      }
      current.stream = p.stream;
      typeBtn.disabled = current.progress;
      refit();
    } else if (f.type === "term_output") {
      if (term && current && current.stream === p.stream) {
        term.write(b64ToBytes(p.data));
      }
    } else if (f.type === "term_closed") {
      if (current && current.stream === p.stream) {
        current.stream = null;
        lastOpen = null;
        setTyping(false);
        typeBtn.disabled = true;
        noteEl.textContent = `Closed (${p.reason || "ended"})`;
      }
    } else if (f.type === "term_error") {
      if (!opening) return;
      const wanted = opening === current;
      opening = null;
      if (!wanted) return requestOpen();
      lastOpen = null;
      noteEl.textContent = p.message || "Could not open that session.";
    }
  }

  // ---------- controls ----------
  typeBtn.addEventListener("click", () => setTyping(!typing));
  closeBtn.addEventListener("click", () => current?.roomTab ? current.roomTab.detach() : close());
  for (const [label, seq] of KEYS) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = label;
    b.addEventListener("click", () => {
      sendInput(seq);
      if (term) term.focus();
    });
    keysEl.appendChild(b);
  }

  // A phone that leaves the app would keep the desk view shrunk, so detach while
  // the page is hidden and reopen the same session when it comes back.
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      if (current) close(false);
    } else reopen();
  });

  return {
    open,
    close,
    reopen,
    checkProgress() {
      if (current && !current.progress && isProgress(current.machine, current.session)) {
        current.progress = true;
        typeBtn.disabled = typeBtn.hidden = true;
        setTyping(false);
      }
    },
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
      if (!active) return;
      active = false;
      // Leaving the view detaches, so other screens get their full size back.
      close();
      view.hidden = true;
    },
    // The socket dropped: every stream is gone on the server side.
    reset() {
      online = false;
      opening = null;
      machines = [];
      if (creating) lostCreate();
      if (current) {
        current.stream = null;
        close(false);
      }
      renderList();
    },
  };
}
