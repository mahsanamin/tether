import { copyText } from "./links.js?v=37";
import { attachCommand, createStars, matches } from "./picker.js?v=37";
import { createPrompts } from "./prompts.js?v=37";
// Terminals view: lists the zellij sessions each connected machine reports, and
// opens one in the browser with xterm.js. View only until "Type" is switched on.
// tether only relays the bytes; the tether-term connector on the machine attaches.
// xterm.js and its fit addon are vendored in /vendor/xterm and load as globals.

const KEYS = [
  ["Esc", "\x1b"],
  ["Enter", "\r"],
  ["Tab", "\t"],
  ["Ctrl-C", "\x03"],
  ["Ctrl-D", "\x04"],
  ["←", "\x1b[D"],
  ["↑", "\x1b[A"],
  ["↓", "\x1b[B"],
  ["→", "\x1b[C"],
  ...Array.from("1234567890", n => [n, n]),
];

function b64ToBytes(b64) {
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

export function createTerminals({ send, setTitle, onPicked, navigate, openLive, place, isProgress, onRoom }) {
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
  const roomBtn = document.getElementById("term-room");
  const keysEl = document.getElementById("term-keys");
  const backBtn = document.getElementById("term-back");
  const fullBtn = document.getElementById("term-full");
  const more = document.getElementById("term-more");
  const textForm = document.getElementById("term-text");
  const line = document.getElementById("term-line");
  const sendBtn = document.getElementById("term-send");

  let machines = [];
  let active = false; // is the Terminals view showing
  let current = null; // one attachment, shared by Rooms and Terminals
  let opening = null; // a term_open waiting for its stream id or error
  let lastOpen = null; // reopened when the page comes back to the front
  let lastTarget = null; // the session the text box was written for
  let typing = false;
  let term = null;
  let fit = null;
  let lastSize = "";
  let resizeTimer = null;

  // ---------- connect a computer ----------
  // Builds a command for the user to run. Nothing here is sent, run or stored.
  const field = id => document.getElementById(id);
  const form = field("machine-form"), machine = field("machine"), host = field("ssh-host"), binary = field("ssh-bin");
  const project = field("with-project"), allow = field("with-create"), advanced = field("advanced");
  const command = field("connector-command"), instructions = field("instructions");
  const status = field("setup-status"), copy = field("copy-command"), folders = field("folders");
  const MAX_FOLDERS = 100; // the connector accepts no more
  const NAME = /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$/;
  const HOST = /^(?:\w[\w.-]*@)?\w[\w.-]*$/;
  let online = false;
  let request = null; // what the command on screen asks for
  let rows = []; // {box, path, label, auto}
  let autoName = true, lastHost = "", folderId = 0;
  const endpoint = new URL("/ws/terminal", document.baseURI);
  endpoint.protocol = location.protocol === "https:" ? "wss:" : "ws:";
  endpoint.username = endpoint.password = "";
  const loopback = /^(localhost$|127\.|\[::1\]$|0\.0\.0\.0$)/i.test(location.hostname);

  const overSsh = () => form.elements.method.value === "ssh";
  // POSIX shell literals, including an embedded apostrophe.
  const quote = value => "'" + value.replaceAll("'", "'\\''") + "'";
  const nickname = text => text.replace(/[^a-zA-Z0-9._-]+/g, "-").replace(/^[._-]+/, "").slice(0, 64).replace(/[._-]+$/, "");

  function hostName(value) {
    const name = value.trim().split("@").at(-1);
    return nickname(/^[\d.]+$/.test(name) ? name : name.split(".")[0]);
  }

  // A short label from the folder name. A repeated name gets a number.
  function suggest(row) {
    const used = new Set(rows.filter(r => r !== row).map(r => r.label.value.toLowerCase()));
    const base = nickname(row.path.value.split("/").filter(Boolean).at(-1) || "") || "folder";
    let label = base;
    for (let n = 2; used.has(label.toLowerCase()); n++) label = base.slice(0, 63 - String(n).length) + "-" + n;
    return label;
  }

  function pathError(path, what) {
    if (!path) return `Enter ${what}.`;
    if (!path.startsWith("/")) return "Start with /. Use the full path, without quotes or ~.";
    if (path !== path.trim()) return "Remove the space at the end of the path.";
    if (/[\p{C}\p{Zl}\p{Zp}]/u.test(path)) return "Remove the hidden characters from the path.";
    return "";
  }

  function fail(input, message) {
    const note = field(input.id + "-error");
    note.textContent = message;
    if (message) input.setAttribute("aria-invalid", "true");
    else input.removeAttribute("aria-invalid");
  }

  function addFolder() {
    const id = "folder-" + ++folderId;
    const box = document.createElement("div");
    box.className = "folder";
    box.setAttribute("role", "group");
    const row = { box, auto: true };
    for (const [key, text, placeholder] of [["path", "Folder on that computer", "/work/app"], ["label", "Label", "app"]]) {
      const label = document.createElement("label"), input = document.createElement("input"), error = document.createElement("small");
      input.id = id + "-" + key;
      input.placeholder = placeholder;
      input.autocapitalize = "none";
      input.spellcheck = false;
      error.id = input.id + "-error";
      error.className = "field-error";
      input.setAttribute("aria-describedby", error.id);
      label.append(text, input, error);
      box.append(label);
      row[key] = input;
    }
    row.label.maxLength = 64;
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "term-btn";
    remove.textContent = "Remove";
    remove.onclick = () => {
      const at = rows.indexOf(row);
      rows.splice(at, 1);
      box.remove();
      refresh();
      (rows[at] || rows.at(-1)).path.focus();
    };
    row.path.addEventListener("input", () => {
      if (row.auto) row.label.value = row.path.value ? suggest(row) : "";
    });
    row.label.addEventListener("input", () => { row.auto = !row.label.value; });
    row.label.addEventListener("change", () => {
      if (row.auto && row.path.value) row.label.value = suggest(row);
    });
    box.append(remove);
    rows.push(row);
    folders.append(box);
    return row;
  }

  // Forget the command on screen, then show only what applies to the choices.
  function refresh() {
    const ssh = overSsh();
    request = null;
    command.textContent = "";
    status.textContent = "";
    copy.textContent = "Copy command";
    instructions.hidden = true;
    form.hidden = false;
    field("form-status").textContent = "";
    if (project.checked && !rows.length) addFolder();
    for (const part of form.querySelectorAll("[data-method]")) part.hidden = part.dataset.method !== (ssh ? "ssh" : "direct");
    host.disabled = !ssh;
    binary.disabled = !ssh || !advanced.open;
    field("create-options").hidden = !allow.checked;
    field("project-options").hidden = !project.checked;
    rows.forEach((row, i) => {
      row.box.setAttribute("aria-label", "Folder " + (i + 1));
      row.box.querySelector("button").hidden = rows.length === 1;
      row.box.querySelector("button").setAttribute("aria-label", "Remove folder " + (i + 1));
      row.path.disabled = row.label.disabled = !project.checked;
    });
    field("add-folder").disabled = rows.length >= MAX_FOLDERS;
    field("loopback").hidden = ssh || !loopback;
    field("machine-help").textContent = ssh ? "Suggested from the host. You can change it." : "Any short nickname for that computer.";
    field("install-where").textContent = ssh ? "On the other computer" : "On the computer you are connecting";
    const typed = host.value.trim(), valid = HOST.test(typed);
    const target = valid ? typed : "office";
    const path = binary.value;
    const program = !binary.disabled && !pathError(path, "") ? (/^[\w./-]+$/.test(path) ? path : quote(path)) : "tether-term";
    field("ssh-example").textContent = valid ? "" : "Replace office with your SSH host.";
    field("ssh-login").textContent = "ssh " + target;
    field("ssh-check").textContent = `ssh ${target} ${quote("command -v zellij && command -v " + program)}`;
  }

  // Access chosen for one computer never carries over to another.
  function dropAccess() {
    field("access-note").hidden = !(project.checked || allow.checked);
    project.checked = allow.checked = false;
    binary.value = "";
    advanced.open = false;
    fail(binary, "");
  }

  function clearSetup() {
    form.reset();
    advanced.open = false;
    rows = [];
    folders.replaceChildren();
    autoName = true;
    lastHost = "";
    field("access-note").hidden = true;
    for (const input of [host, machine, binary]) fail(input, "");
    refresh();
  }

  function openSetup() {
    const box = field("setup");
    if (box.hidden) clearSetup();
    box.hidden = false;
    field("connect-from-rooms").hidden = true;
    field(form.hidden ? "run-title" : "setup-title").focus();
  }

  form.addEventListener("input", event => {
    const input = event.target;
    if (input.name === "method") {
      dropAccess();
      if (autoName) machine.value = overSsh() ? hostName(host.value) : "";
      for (const other of [host, machine, binary]) fail(other, "");
    } else if (input === host) {
      if (autoName) machine.value = hostName(host.value);
      fail(machine, "");
    } else if (input === machine) autoName = !machine.value;
    else if (input === allow || input === project) field("access-note").hidden = true;
    if (input.id && field(input.id + "-error")) fail(input, "");
    // A new path or label can settle a clash reported on another row.
    if (rows.some(r => r.path === input || r.label === input)) for (const r of rows) for (const i of [r.path, r.label]) fail(i, "");
    refresh();
  });
  host.addEventListener("change", () => {
    const value = host.value.trim();
    if (!HOST.test(value)) return;
    if (lastHost && value !== lastHost) {
      dropAccess();
      refresh();
    }
    lastHost = value;
  });
  machine.addEventListener("change", () => {
    if (autoName && overSsh()) machine.value = hostName(host.value);
  });
  advanced.addEventListener("toggle", () => {
    if (binary.disabled !== (!overSsh() || !advanced.open)) refresh();
  });
  field("add-folder").onclick = () => {
    if (rows.length >= MAX_FOLDERS) return;
    const row = addFolder();
    refresh();
    row.path.focus();
  };

  function nameError(name) {
    if (!name) return "Enter a name for this computer.";
    if (!NAME.test(name)) return "Start with a letter or digit. Use only letters, digits, dots, dashes and underscores.";
    if (machines.some(m => m.name === name)) return `${name} is already connected. For another computer, choose a different name. To change this one, stop its connector first.`;
    return "";
  }

  form.onsubmit = event => {
    event.preventDefault();
    refresh();
    const ssh = overSsh(), name = machine.value.trim(), target = host.value.trim();
    const checks = [];
    if (ssh) checks.push([host, HOST.test(target) ? "" : "Enter an SSH alias or user@host, with no options or port."]);
    checks.push([machine, nameError(name)]);
    if (!binary.disabled && binary.value) checks.push([binary, pathError(binary.value, "the path")]);
    if (project.checked) {
      const paths = new Set(), labels = new Set();
      for (const row of rows) {
        const path = row.path.value, label = row.label.value.trim();
        const folder = path.replace(/\/+$/, "") || "/", key = label.toLowerCase();
        checks.push([row.path, pathError(path, "the full folder path") || (paths.has(folder) ? "This folder is already in the list." : "")]);
        checks.push([row.label, !label ? "Enter a label." : !NAME.test(label) ? "Start with a letter or digit. Use only letters, digits, dots, dashes and underscores."
          : labels.has(key) ? "Another folder has this label. Choose a different one." : ""]);
        paths.add(folder);
        labels.add(key);
      }
    }
    for (const [input, message] of checks) fail(input, message);
    const invalid = checks.find(([, message]) => message);
    if (!online) field("form-status").textContent = "Tether is offline, so it cannot check the name. Try again when it reconnects.";
    else if (!/^[a-zA-Z0-9.:[\]_-]+$/.test(endpoint.host)) field("form-status").textContent = "Open Tether at a plain host name or address first.";
    else if (!invalid) return showCommand(ssh, name, target);
    if (invalid) invalid[0].focus();
  };

  function showCommand(ssh, name, target) {
    const list = project.checked ? rows.map(r => [r.label.value.trim(), r.path.value]) : [];
    const args = ["uv run", ssh ? "tether-ssh " + target : "tether-term", "--machine", name, "--url", quote(endpoint.href)];
    if (!binary.disabled && binary.value) args.push("--remote-bin", quote(binary.value));
    for (const [label, path] of list) args.push("--project", quote(label + "=" + path));
    if (allow.checked) args.push("--allow-new-terminals");
    request = { name, ssh, create: allow.checked, projects: list.map(([label]) => label) };
    command.textContent = args.join(" ");
    field("run-title").textContent = "Connect " + name;
    field("run-where").textContent = ssh
      ? `On the Tether server, open a terminal in its Tether checkout and run this. It logs in to ${target} and starts tether-term there.`
      : `On ${name}, open a terminal in its Tether checkout and run this.` + (loopback ? " This address only works on the server itself." : "");
    field("run-access").replaceChildren(...[
      "Existing terminals: view only until you enable typing",
      "New terminals: " + (allow.checked ? "allowed" : "off"),
      ...(list.length ? list.map(([label, path]) => `Agent folder ${label}: ${path}`) : ["Coding agents: off"]),
    ].map(text => {
      const item = document.createElement("li");
      item.textContent = text;
      return item;
    }));
    form.hidden = true;
    instructions.hidden = false;
    updateSetup();
    field("run-title").focus();
  }

  field("edit-setup").onclick = () => {
    refresh();
    field("setup-title").focus();
  };
  field("cancel-setup").onclick = () => {
    clearSetup();
    field("setup").hidden = true;
    field("connect-from-rooms").hidden = false;
    field("connect-from-rooms").focus();
  };
  copy.onclick = async () => {
    const text = command.textContent;
    let outcome = "Copied";
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      outcome = "Select the command to copy manually";
    }
    if (!text || command.textContent !== text) return; // edited or closed meanwhile
    copy.textContent = outcome;
    if (outcome !== "Copied") window.getSelection().selectAllChildren(command);
  };

  function progress() {
    const { name, ssh, create, projects } = request;
    const m = machines.find(m => m.name === name);
    if (!online) return "Connection lost. Rechecking…";
    if (!m) return `Waiting for ${name}…`;
    if ((m.transport === "ssh") !== ssh) return `A computer named ${name} connected another way. Choose Edit and use a different name.`;
    const allowed = m.projects || [];
    const missing = projects.filter(p => !allowed.includes(p)), extra = allowed.filter(p => !projects.includes(p));
    if (missing.length) return `${name} connected, but these folders are missing: ${missing.join(", ")}. Check that it is running this command.`;
    if (extra.length || (m.create && !create)) return `${name} connected with access this command does not include. Stop its older connector, then run this command.`;
    if (!m.reported) return `${name} connected. Checking sessions…`;
    if (m.error) return `${name} connected. ${m.error}`;
    if (create && !m.create) return `${name} connected, but new terminals are off. Check Zellij and the Tether version on that computer.`;
    if (projects.length && !m.providers?.length) return `${name} connected, but no coding agent was found. Check Codex or Claude Code on that computer.`;
    if (projects.length) return `${name} connected. Open Rooms to add an agent.`;
    return m.sessions.some(s => !s.exited)
      ? `${name} connected. Open Terminals to view a session.`
      : `${name} connected. It has no open sessions yet. On ${name}, run zellij --session demo${create ? ", or choose New terminal in Terminals" : ""}.`;
  }

  function updateSetup() {
    field("connection").textContent = !online
      ? "Connecting to Tether…" : machines.length ? `${machines.length} computer${machines.length === 1 ? "" : "s"} connected` : "Connect the computer where you run Zellij.";
    if (!request) return;
    const text = progress();
    if (status.textContent !== text) status.textContent = text;
  }
  clearSetup();


  // ---------- list ----------
  const panels = new Map(listEls.map(el => [el, createPrompts(el, send, (machine, session, pane) => {
    open(machine, session, pane);
    if (onPicked) onPicked();
  })]));
  const search = document.getElementById("find-session");
  const coverage = document.getElementById("input-coverage");
  search.addEventListener("input", renderList);
  const stars = createStars(() => renderList());
  const starredOnly = document.getElementById("starred-only");
  starredOnly.addEventListener("click", () => {
    starredOnly.setAttribute("aria-pressed", String(starredOnly.getAttribute("aria-pressed") !== "true"));
    renderList();
  });
  // A starred session that is not listed now. It is a shortcut, so it stays
  // until it is forgotten, and it never opens anything else.
  function savedRow({ machine, session }) {
    const m = machines.find(m => m.name === machine), li = document.createElement("li");
    li.className = "term-none term-saved";
    const text = document.createElement("span");
    text.textContent = `★ ${session} on ${machine} · ${!m ? "Computer offline" : m.error || m.reported === false ? "Not available now" : "Not running"}`;
    const forget = document.createElement("button");
    forget.type = "button";
    forget.className = "term-btn forget-star";
    forget.textContent = "Forget";
    forget.setAttribute("aria-label", `Forget ${session} on ${machine}`);
    forget.addEventListener("click", () => stars.toggle(machine, session));
    li.append(text, forget);
    return li;
  }
  function renderList() {
    const monitored = machines.filter(m => m.monitored).map(m => m.name);
    coverage.textContent = monitored.length
      ? "Git editor connections enabled on " + monitored.join(", ") + "."
      : "No connected computer has Git editor monitoring enabled.";
    search.hidden = !machines.length;
    drawCreate();
    const query = search.value.trim().toLowerCase();
    updateSetup();
    const saved = stars.list();
    if (!saved.length) starredOnly.setAttribute("aria-pressed", "false");
    starredOnly.hidden = !saved.length;
    const onlyStars = starredOnly.getAttribute("aria-pressed") === "true";
    // A new list must not drop keyboard focus.
    const active = document.activeElement, held = listEls.find(el => el.contains(active)) && active.getAttribute("aria-label");
    const heldIn = active?.closest(".term-list");
    for (const el of listEls) {
      panels.get(el)(machines);
      while (el.childElementCount > 1) el.lastElementChild.remove();
      if (!machines.length) {
        const li = document.createElement("li");
        li.className = "term-none";
        li.textContent = online ? "Your sessions will appear here once a computer connects." : "Waiting for the server…";
        el.appendChild(li);
        if (el.id === "term-pick") el.append(...saved.map(savedRow));
        continue;
      }
      const picking = el.id === "term-pick", filter = picking && (query || onlyStars);
      let found = 0;
      for (const m of machines) {
        const sessions = filter ? m.sessions.filter(s => matches(query, [m.name, s.name, ...(s.tabs || [])])
          && (!onlyStars || stars.has(m.name, s.name))) : [...m.sessions];
        if (picking) sessions.sort((a, b) => Number(stars.has(m.name, b.name)) - Number(stars.has(m.name, a.name)));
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
            const hit = tab => query.split(/\s+/).some(word => tab.toLowerCase().includes(word));
            if (picking && query) tabs.sort((a, b) => Number(hit(b)) - Number(hit(a)));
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
          // Make or open a room for this exact session, without attaching it.
          if (el.id === "term-pick" && !s.exited && !isProgress(m.name, s.name)) {
            const link = document.createElement("button");
            link.type = "button";
            link.className = "term-btn term-room";
            link.textContent = "Room";
            link.disabled = !online;
            link.setAttribute("aria-label", `Room for ${s.name} on ${m.name}`);
            link.addEventListener("click", () => onRoom(m.name, s.name));
            li.append(link);
          }
          if (picking && !isProgress(m.name, s.name)) {
            const star = document.createElement("button"), on = stars.has(m.name, s.name);
            star.type = "button";
            star.className = "term-btn term-star";
            star.textContent = on ? "★" : "☆";
            star.title = on ? "Starred. Shown first." : "Star to show it first";
            star.setAttribute("aria-pressed", String(on));
            star.setAttribute("aria-label", `Star ${s.name} on ${m.name}`);
            star.addEventListener("click", () => stars.toggle(m.name, s.name));
            li.append(star);
          }
          el.appendChild(li);
        }
      }
      const away = picking ? saved.filter(p => matches(query, [p.machine, p.session])
        && !machines.some(m => m.name === p.machine && !m.error && m.sessions.some(s => s.name === p.session))) : [];
      if (filter && !found && !away.length) {
        const empty = document.createElement("li");
        empty.className = "term-none";
        empty.textContent = "No matching sessions. Try a different name.";
        el.append(empty);
      }
      el.append(...away.map(savedRow));
    }
    if (held && !heldIn.contains(document.activeElement)) {
      [...heldIn.querySelectorAll("button")].find(b => b.getAttribute("aria-label") === held)?.focus({ preventScroll: true });
    }
    drawMore();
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
    if (target) action("Open", () => openLive(target.machine, target.session, null, origin, { fresh: true }));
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
    if (here) openLive(p.machine, p.session, null, done.place, { fresh: true });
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
      return send("term_input", { stream: current.stream, data });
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
    keysEl.hidden = textForm.hidden = !on;
    drawNote();
    if (term) term.options.disableStdin = !on;
    drawSend();
    if (current?.stream && !current.progress) {
      send("term_typing", { stream: current.stream, on });
    }
    // On a touch screen the text box is the easier way to type.
    if (on && matchMedia("(pointer: coarse)").matches && line.offsetWidth) line.focus();
    else if (on && term) term.focus();
    setTimeout(refit, 0);
  }

  function drawNote() {
    if (!current) return;
    const label = current.roomTab?.label || (current.progress ? "Agent progress" : "");
    noteEl.textContent = [label, typing ? "Keys go to this session" : "View only",
      current.again && !typing ? "Opened again, typing is off" : ""].filter(Boolean).join(" · ");
  }

  // Text goes out only with Send, and never presses Enter by itself. Control
  // characters in pasted text are dropped, so it cannot carry a key press.
  function drawSend() {
    sendBtn.disabled = !typing || !current?.stream || !line.value;
  }
  line.addEventListener("input", drawSend);
  textForm.addEventListener("submit", event => {
    event.preventDefault();
    const text = line.value.replace(/\p{Cc}/gu, "");
    if (!text || !sendInput(text)) return;
    line.value = "";
    drawSend();
  });

  // How to reach the same session from a terminal on its own computer. The
  // computer's name here is only a label, so it is never put in a command.
  function drawMore() {
    const live = !!current && !current.progress && machines.some(m => m.name === current.machine && !m.error
      && m.sessions.some(s => s.name === current.session && !s.exited));
    const command = live ? attachCommand(current.session) : "";
    field("term-attach").hidden = !command;
    if (field("attach-command").textContent === command) return;
    field("attach-command").textContent = command;
    field("attach-title").textContent = command && "Attach on " + current.machine;
    field("copy-attach").textContent = "Copy command";
  }
  field("copy-attach").addEventListener("click", async () => {
    const code = field("attach-command"), text = code.textContent, done = await copyText(text);
    if (code.textContent !== text) return;
    field("copy-attach").textContent = done ? "Copied" : "Select the command to copy it";
    if (!done) window.getSelection().selectAllChildren(code);
  });
  more.addEventListener("keydown", event => {
    if (event.key !== "Escape" || !more.open) return;
    event.preventDefault();
    event.stopPropagation();
    more.open = false;
    more.querySelector("summary").focus();
  });
  document.addEventListener("pointerdown", event => {
    if (more.open && !more.contains(event.target)) more.open = false;
  });

  // Full screen covers the page, so the rest of it cannot take focus. On a
  // phone it follows the visible part of the screen above the keyboard.
  let covered = [];
  const viewport = window.visualViewport;
  function fitFull() {
    const on = "full" in openEl.dataset && viewport && Math.abs(viewport.scale - 1) < 0.01;
    openEl.style.height = on ? viewport.height + "px" : "";
    openEl.style.top = on ? viewport.offsetTop + "px" : "";
  }
  viewport?.addEventListener("resize", fitFull);
  viewport?.addEventListener("scroll", fitFull);
  function setFull(on) {
    if (on === "full" in openEl.dataset) return;
    openEl.toggleAttribute("data-full", on);
    fullBtn.setAttribute("aria-pressed", String(on));
    fullBtn.textContent = on ? "Exit full screen" : "Full screen";
    more.open = false;
    for (const item of covered) item.inert = false;
    covered = [];
    if (on) for (let at = openEl; at !== document.body; at = at.parentElement) {
      for (const other of at.parentElement.children) if (other !== at && !other.inert) {
        other.inert = true;
        covered.push(other);
      }
    }
    fitFull();
    setTimeout(refit, 0);
  }
  fullBtn.addEventListener("click", () => {
    setFull(!("full" in openEl.dataset));
    fullBtn.focus({ preventScroll: true });
  });
  // Escape belongs to the program while typing in the terminal.
  openEl.addEventListener("keydown", event => {
    if (event.key !== "Escape" || event.isComposing || !("full" in openEl.dataset) || (typing && screenEl.contains(event.target))) return;
    event.preventDefault();
    setFull(false);
    fullBtn.focus({ preventScroll: true });
  }, true);

  // term_error carries no target. Wait for the previous reply before opening
  // the latest choice, even if the user switched back to the same name.
  function requestOpen() {
    if (opening || !current || current.stream) return;
    const { machine, session } = current;
    opening = current;
    lastSize = `${term.rows}x${term.cols}`;
    if (send("term_open", { machine, session, rows: term.rows, cols: term.cols })) return;
    opening = null;
    noteEl.textContent = "Offline. Reconnecting…";
  }

  // back is where a terminal opened from a room returns to: {title, go}.
  function open(machine, session, pane, roomTab, back, again) {
    // Text written for one session is never left in the box for another.
    if (lastTarget?.machine !== machine || lastTarget.session !== session) line.value = "";
    lastTarget = { machine, session };
    const full = !!again && "full" in openEl.dataset;
    release();
    setFull(full);
    const progress = roomTab?.progress || isProgress(machine, session);
    current = { machine, session, roomTab, progress, back, again, stream: null };
    lastOpen = { machine, session, pane, roomTab, back };
    (roomTab ? dock : view).append(openEl);
    emptyEl.hidden = !roomTab;
    openEl.hidden = false;
    nameEl.textContent = [session, machine, pane && "Select pane " + pane].filter(Boolean).join(" · ");
    typeBtn.hidden = progress;
    roomBtn.hidden = progress || !!roomTab;
    backBtn.hidden = !back;
    backBtn.textContent = back ? "← " + back.title : "";
    more.open = false;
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
    setFull(false);
    more.open = false;
    openEl.hidden = true;
    emptyEl.hidden = false;
    view.append(openEl);
    if (active) setTitle("Terminals");
    renderList();
  }

  function reopen(room = false) {
    if (!online || document.hidden || current || !lastOpen) return;
    const { machine, session, pane, roomTab, back } = lastOpen;
    if (roomTab ? room : active) open(machine, session, pane, roomTab, back, true);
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
      drawSend();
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
  roomBtn.addEventListener("click", () => {
    if (!current || !online) return;
    setFull(false);
    onRoom(current.machine, current.session, true);
  });
  backBtn.addEventListener("click", () => current?.back?.go());
  closeBtn.addEventListener("click", () => current?.roomTab ? current.roomTab.detach() : close());
  for (const [label, seq] of KEYS) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = label;
    b.dataset.key = label;
    b.setAttribute("aria-label", "Press " + ({ "←": "Left", "↑": "Up", "↓": "Down", "→": "Right" }[label] || label));
    // Leave focus where it is, so a phone keyboard neither opens nor closes.
    b.addEventListener("pointerdown", event => event.preventDefault());
    b.addEventListener("mousedown", event => event.preventDefault());
    b.addEventListener("click", () => sendInput(seq));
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
    setup: openSetup,
    checkProgress() {
      if (current && !current.progress && isProgress(current.machine, current.session)) {
        current.progress = true;
        typeBtn.disabled = typeBtn.hidden = roomBtn.hidden = true;
        setTyping(false);
        drawMore();
      }
    },
    // Is the chosen session connected, or on its way?
    live: () => !!current && (!!current.stream || opening === current),
    // The same connection under a new name, after the room shared it.
    label(text) {
      if (!current?.roomTab) return;
      current.roomTab.label = text;
      drawNote();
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
