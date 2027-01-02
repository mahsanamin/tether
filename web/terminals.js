import { sameTab } from "./room-tabs.js?v=104";
import { providerFix, providerNote } from "./agents.js?v=104";
import { copyText, itemKey, linkTo } from "./links.js?v=104";
import { button, node, visibleViewport } from "./dom.js?v=104";
import { createManagement, identity, offersManagement, requestId, sameIdentity } from "./management.js?v=104";
import { CONNECTOR_ARCHIVE, createPairing, hostProblem } from "./pairing.js?v=104";
import { attachCommand, createShortcuts, createSessionBrowser, createStars, createTypingDefault, showStar } from "./picker.js?v=104";
import { createPrompts, promptCoverage } from "./prompts.js?v=104";
import { createPhotos } from "./photos.js?v=104";
import { attachTerminalHistory } from "./terminal-history.js?v=104";
import { createTerminalText } from "./terminal-text.js?v=104";
import { createTerminalTabs, terminalTabs } from "./terminal-tabs.js?v=104";
import { serveOrigin } from "./signin.js?v=104";
import { drawQuota } from "./quota.js?v=104";
// Terminals view: lists the zellij sessions each connected machine reports, and
// opens one in the browser with xterm.js. Each stream starts view only.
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

export function createTerminals({ send, reconnect, onPicked, address, navigate, showView, openLive, place, isProgress, inRoom, retire, roomLabel, onRoom, chatLabel, onChat }) {
  const sidebar = document.getElementById("term-list"), picker = document.getElementById("term-pick");
  const view = document.getElementById("term-view");
  const emptyEl = document.getElementById("term-empty");
  const openEl = document.getElementById("term-open");
  const dock = document.getElementById("room-terminals");
  const nameEl = document.getElementById("term-name");
  const noteEl = document.getElementById("term-note");
  const screenEl = document.getElementById("term-screen");
  const interruption = document.getElementById("term-interruption");
  const retryBtn = document.getElementById("term-retry");
  const typeBtn = document.getElementById("term-type");
  const closeBtn = document.getElementById("term-close");
  const roomBtn = document.getElementById("term-room");
  const joinBtn = document.getElementById("term-join-chat");
  const keysEl = document.getElementById("term-keys");
  const fullBtn = document.getElementById("term-full");
  const more = document.getElementById("term-more");
  const textForm = document.getElementById("term-text");
  const line = document.getElementById("term-line");
  const sendBtn = document.getElementById("term-send");

  let machines = [];
  let active = false; // is the Terminals view showing
  let current = null; // one attachment, shared by Rooms and Terminals
  let opening = null; // a term_open waiting for its stream id or error
  let streamTimer;
  let hiddenViewer = null; // a working standalone stream kept briefly without input
  let lastOpen = null; // this page's choice survives replacement of its stream
  const tabChoices = new Map(); // confirmed standalone choices in this page
  let sessionLink = null; // a preview, or a reload waiting for live data
  const navigation = performance.getEntriesByType?.("navigation")[0]?.type;
  const reloading = (navigation ? navigation === "reload" : performance.navigation?.type === 1)
    && !(serveOrigin && history.state?.tetherLogin === "link");
  // A reload can return to this viewer. Other pages, including a tab that
  // starts with a copy of its opener's sessionStorage, get their own ID.
  const viewer = (() => {
    const key = "tether-terminal-viewer", id = requestId();
    try {
      const previous = sessionStorage.getItem(key);
      if (reloading && /^[0-9a-f]{32}$/.test(previous)) return previous;
      sessionStorage.setItem(key, id);
    } catch {}
    return id;
  })();
  const seenStreams = new Set(); // a repeated reply cannot confirm a later open
  let progressKnown = false; // a fresh room snapshot identifies non-reserved progress displays
  let typing = false;
  let ready = false; // the live stream is verified enough for a local tap
  let historyView, reading = false;
  const canType = () => typing && !reading;
  let term = null;
  let fit = null;
  let lastSize = "";
  let resizeTimer = null;

  // ---------- connect a computer ----------
  // Direct and manual commands stay local. Pairing sends public settings only.
  const field = id => document.getElementById(id);
  const form = field("machine-form"), machine = field("machine"), host = field("ssh-host"), binary = field("ssh-bin");
  const project = field("with-project"), allow = field("with-create"), advanced = field("advanced");
  const manage = field("with-manage");
  const command = field("connector-command"), instructions = field("instructions");
  const status = field("setup-status"), folders = field("folders"), direct = field("direct-options");
  const INSTALL = "zellij --version && uv tool install --python 3.12 '" + CONNECTOR_ARCHIVE + "'";
  const TOOL_PATH = '"$(uv tool dir --bin)/tether-term"';
  const copies = [...field("setup").querySelectorAll("[data-copy]")].map(button => [button, button.textContent]);
  let copyVersion = 0;
  const MAX_FOLDERS = 100, MAX_PROFILES = 32; // connector limits
  const NAME = /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$/;
  const PROFILE = /^[a-zA-Z0-9][a-zA-Z0-9._-]{0,31}$/;
  const HOST = /^(?:\w[\w.-]*@)?\w[\w.-]*$/;
  let online = false;
  let request = null; // what the command on screen asks for
  const rows = [], profiles = [];
  const port = field("pair-port");
  const pairing = createPairing({ send, navigate, resume: resumePairing });
  let autoName = true, lastComputer = "", rowId = 0;
  const endpoint = new URL("/ws/terminal", serveOrigin || document.baseURI);
  endpoint.protocol = location.protocol === "https:" ? "wss:" : "ws:";
  endpoint.username = endpoint.password = "";
  const loopback = /^(localhost$|127\.|\[::1\]$|0\.0\.0\.0$)/i.test(location.hostname);

  const persistent = () => form.elements.method.value === "pair";
  const overSsh = () => form.elements.method.value !== "direct";
  const computer = () => persistent() ? host.value + ":" + port.value : (overSsh() ? host : machine).value.trim();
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

  function addRow(kind, list, fields) {
    const id = kind + "-" + ++rowId;
    const box = document.createElement("div");
    box.className = kind;
    box.setAttribute("role", "group");
    const row = { box };
    for (const [key, text, placeholder] of fields) {
      const label = document.createElement("label"), input = document.createElement("input"), error = document.createElement("small");
      input.id = id + "-" + key;
      input.placeholder = placeholder;
      input.autocomplete = "off";
      input.autocapitalize = "none";
      input.setAttribute("autocorrect", "off");
      input.spellcheck = false;
      error.id = input.id + "-error";
      error.className = "field-error";
      input.setAttribute("aria-describedby", error.id);
      label.append(text, input, error);
      box.append(label);
      row[key] = input;
    }
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "term-btn";
    remove.textContent = "Remove";
    remove.onclick = () => {
      const at = list.indexOf(row);
      list.splice(at, 1);
      box.remove();
      clearErrors(list);
      refresh();
      const next = list[at] || list.at(-1);
      (next ? next.box.querySelector("input") : field("add-" + kind)).focus();
    };
    box.append(remove);
    list.push(row);
    field(kind + "s").append(box);
    return row;
  }

  function clearErrors(list) {
    for (const row of list) for (const input of [row.path, row.label || row.name]) fail(input, "");
  }

  function addFolder() {
    const row = addRow("folder", rows, [["path", "Folder on that computer", "/work/app"], ["label", "Label", "app"]]);
    row.auto = true;
    row.label.maxLength = 64;
    row.path.addEventListener("input", () => {
      if (row.auto) row.label.value = row.path.value ? suggest(row) : "";
    });
    row.label.addEventListener("input", () => { row.auto = !row.label.value; });
    row.label.addEventListener("change", () => {
      if (row.auto && row.path.value) row.label.value = suggest(row);
    });
    return row;
  }

  // Forget the command on screen, then show only what applies to the choices.
  function refresh() {
    const ssh = overSsh();
    request = null;
    field("pair-finish").hidden = true;
    field("pair-result").value = field("pair-problem").textContent = "";
    field("manual-run").hidden = field("command-help").hidden = field("edit-setup").hidden = persistent();
    field("manual-ready").hidden = persistent();
    field("pair-choice").hidden = !pairing.enabled() && !persistent();
    field("command-actions").hidden = command.hidden = field("run-where").hidden = false;
    instructions.classList.toggle("pair-instructions", persistent());
    command.textContent = "";
    direct.hidden = true;
    field("first-run").checked = true;
    field("command-help").open = false;
    field("profile-version").hidden = true;
    field("run-access").replaceChildren();
    field("run-where").textContent = "";
    field("run-title").textContent = "";
    status.textContent = "";
    delete status.dataset.state;
    resetCopies();
    instructions.hidden = true;
    form.hidden = false;
    field("form-status").textContent = "";
    if (project.checked && !rows.length) addFolder();
    for (const part of form.querySelectorAll("[data-method]")) part.hidden = !part.dataset.method.split(" ").includes(form.elements.method.value);
    field("host-label").textContent = persistent() ? "Host name or IP address" : "SSH host";
    host.placeholder = persistent() ? "office or 100.64.0.8" : "office or user@host";
    field("ssh-host-help").textContent = persistent() ? "An address the Tether host can reach, such as a VPN name." : "What you type after ssh on the server.";
    host.disabled = !ssh;
    port.disabled = !persistent();
    binary.disabled = persistent() || !ssh || !advanced.open;
    field("ssh-path").hidden = field("copy-path").hidden = binary.disabled;
    field("create-options").hidden = !allow.checked;
    manage.disabled = !allow.checked;
    if (!allow.checked) manage.checked = false;
    field("manage-warning").hidden = !manage.checked;
    field("project-options").hidden = !project.checked;
    if (!project.checked) {
      profiles.length = 0;
      field("profiles").replaceChildren();
      field("provider-tips").open = false;
    }
    rows.forEach((row, i) => {
      row.box.setAttribute("aria-label", "Folder " + (i + 1));
      row.box.querySelector("button").hidden = rows.length === 1;
      row.box.querySelector("button").setAttribute("aria-label", "Remove folder " + (i + 1));
      row.path.disabled = row.label.disabled = !project.checked;
    });
    field("add-folder").disabled = rows.length >= MAX_FOLDERS;
    profiles.forEach((row, i) => {
      row.box.setAttribute("aria-label", "Claude profile " + (i + 1));
      row.box.querySelector("button").setAttribute("aria-label", "Remove Claude profile " + (i + 1));
    });
    field("profile-help").hidden = !profiles.length;
    field("add-profile").disabled = profiles.length >= MAX_PROFILES;
    field("loopback").hidden = ssh || !loopback;
    field("machine-help").textContent = ssh ? "Suggested from the host. You can change it." : "Any short nickname for that computer.";
    field("install-where").textContent = ssh ? "On the remote computer" : "On the computer you are connecting";
    field("ssh-install").textContent = ssh && !persistent() ? INSTALL : "";
    field("ssh-path").textContent = binary.disabled ? "" : `printf '%s\\n' ${TOOL_PATH}`;
    const typed = host.value.trim(), valid = HOST.test(typed);
    const target = valid ? typed : "office";
    const path = binary.value;
    const program = !binary.disabled && !pathError(path, "") ? (/^[\w./-]+$/.test(path) ? path : quote(path)) : "tether-term";
    field("ssh-example").textContent = valid ? "" : "Replace office with your SSH host.";
    field("ssh-login").textContent = ssh ? "ssh " + target : "";
    field("ssh-check").textContent = ssh ? `ssh ${target} ${quote("command -v zellij && command -v " + program)}` : "";
    field("agent-where").textContent = ssh
      ? "Set up agents on the remote computer" + (valid ? " (" + typed + ")" : "")
      : "Set up agents on " + (NAME.test(machine.value.trim()) ? machine.value.trim() : "the computer you are connecting");
    const checks = ["command -v codex", "command -v claude", 'echo "TETHER_PROVIDERS=${TETHER_PROVIDERS-unset}"'];
    field("agent-check").textContent = !ssh || persistent() ? checks.join("\n")
      : valid ? `ssh ${typed} ${quote(checks.join("; "))}` : "Enter your SSH host above to see the check.";
  }

  // Access chosen for one computer never carries over to another.
  function dropAccess() {
    field("access-note").hidden = !(project.checked || allow.checked);
    project.checked = allow.checked = manage.checked = false;
    rows.length = 0;
    folders.replaceChildren();
    lastComputer = "";
    binary.value = "";
    advanced.open = false;
    fail(binary, "");
  }

  function clearSetup() {
    form.reset();
    if (pairing.enabled()) field("pair-mode").checked = true;
    field("pair-port-options").open = false;
    dropAccess();
    autoName = true;
    for (const input of [host, machine, port]) fail(input, "");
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
      host.value = "";
      port.value = "22";
      field("pair-port-options").open = false;
      if (autoName) machine.value = overSsh() ? hostName(host.value) : "";
      for (const other of [host, machine, binary, port]) fail(other, "");
    } else if (input === host) {
      if (autoName) machine.value = hostName(host.value);
      fail(machine, "");
    } else if (input === machine) autoName = !machine.value;
    else if (input === allow || input === project || input === manage) field("access-note").hidden = true;
    // Enter can submit a new address before the field loses focus.
    if (lastComputer && lastComputer !== computer()) dropAccess();
    if (input.id && field(input.id + "-error")) fail(input, "");
    // A new path or label can settle a clash reported on another row.
    if (folders.contains(input)) clearErrors(rows);
    if (field("profiles").contains(input)) clearErrors(profiles);
    refresh();
  });
  form.addEventListener("change", () => {
    const value = computer();
    lastComputer = persistent() ? (host.value ? value : "") : (overSsh() ? HOST : NAME).test(value) ? value : "";
  });
  machine.addEventListener("change", () => {
    if (autoName && overSsh()) machine.value = hostName(host.value);
  });
  advanced.addEventListener("toggle", () => {
    if (binary.disabled !== (persistent() || !overSsh() || !advanced.open)) refresh();
  });
  field("add-folder").onclick = () => {
    if (rows.length >= MAX_FOLDERS) return;
    const row = addFolder();
    refresh();
    row.path.focus();
  };
  field("add-profile").onclick = () => {
    if (!project.checked || profiles.length >= MAX_PROFILES) return;
    const row = addRow("profile", profiles, [
      ["name", "Public name", "e.g. work"],
      ["path", "Private configuration directory", "Full path starting with /"],
    ]);
    refresh();
    row.name.focus();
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
    if (persistent()) {
      checks.push([host, hostProblem(host.value)]);
      const valid = /^[1-9]\d{0,4}$/.test(port.value) && Number(port.value) <= 65535;
      if (!valid) field("pair-port-options").open = true;
      checks.push([port, valid ? "" : "Enter a port from 1 to 65535."]);
    } else if (ssh) checks.push([host, HOST.test(target) ? "" : "Enter an SSH alias or user@host, with no options or port."]);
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
      const names = new Set();
      for (const row of profiles) {
        const alias = row.name.value;
        checks.push([row.name, !alias ? "Enter a profile name." : !PROFILE.test(alias)
          ? "Use 1 to 32 characters (A-Z, a-z, 0-9, dot, dash or underscore). Start with a letter or digit."
          : names.has(alias) ? "Another profile has this name. Choose a different one." : ""]);
        checks.push([row.path, pathError(row.path.value, "the full configuration directory path")]);
        names.add(alias);
      }
    }
    for (const [input, message] of checks) fail(input, message);
    const invalid = checks.find(([, message]) => message);
    if (!online) field("form-status").textContent = "Tether is offline, so it cannot check the name. Try again when it reconnects.";
    else if (!/^[a-zA-Z0-9.:[\]_-]+$/.test(endpoint.host)) field("form-status").textContent = "Open Tether at a plain host name or address first.";
    else if (!invalid) return showCommand(ssh, name, target);
    if (invalid) invalid[0].focus();
  };

  async function showCommand(ssh, name, target) {
    lastComputer = computer();
    const list = project.checked ? rows.map(r => [r.label.value.trim(), r.path.value]) : [];
    const named = project.checked ? profiles.map(r => [r.name.value, r.path.value]) : [];
    const args = ["--machine", name];
    if (!persistent()) args.push("--url", quote(endpoint.href));
    if (!binary.disabled && binary.value) args.push("--remote-bin", quote(binary.value));
    for (const [label, path] of list) args.push("--project", quote(label + "=" + path));
    for (const [alias, path] of named) args.push("--claude-profile", quote(alias + "=" + path));
    if (allow.checked) args.push("--allow-new-terminals");
    if (allow.checked && manage.checked) args.push("--allow-manage-terminals");
    request = { name, ssh, pair: persistent(), args: args.join(" "), create: allow.checked, manage: manage.checked, projects: list.map(([label]) => label), profiles: named.map(([alias]) => alias) };
    field("run-title").textContent = "Connect " + name;
    direct.hidden = field("direct-help").hidden = ssh;
    if (request.pair) {
      const draft = request;
      field("show-command").disabled = true;
      field("form-status").textContent = "Preparing a dedicated SSH key…";
      try {
        const line = await pairing.prepare(draft, target, Number(port.value));
        if (request !== draft) return;
        command.textContent = line;
        command.scrollTop = 0;
        field("run-where").textContent = `Run this once on ${name} as the user who owns the sessions. Copy the line starting with tether1 before closing that terminal.`;
      } catch (e) {
        if (request === draft) {
          request = null;
          field("form-status").textContent = e.message;
        }
        return;
      } finally {
        field("show-command").disabled = false;
      }
    } else if (ssh) {
      command.textContent = `uv run tether-ssh ${target} ${request.args}`;
      field("run-where").textContent = `On the Tether server, open a terminal in its Tether checkout and run this. It logs in to ${target} and starts tether-term there.`;
    } else showDirectCommand();
    field("run-access").replaceChildren(...[
      request.pair ? "SSH access: only the Tether connector" : "Existing terminals: typing off by default",
      "New terminals: " + (allow.checked ? "allowed" : "off"),
      "Rename and end · " + (manage.checked ? "verified new sessions only. Ending stops running commands." : "off"),
      ...(list.length ? list.map(([label, path]) => request.pair ? `Agent folder ${label}` : `Agent folder ${label}: ${path}`) : ["Coding agents: off"]),
      ...(named.length ? ["Claude profiles · " + request.profiles.join(", ")] : []),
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

  function resumePairing(row) {
    if (request?.id === row.id) {
      field("pair-result").focus();
      return;
    }
    if (!field("setup").hidden) clearSetup();
    openSetup();
    request = { id: row.id, name: row.machine, pair: true, resumed: true, profiles: [] };
    field("run-title").textContent = "Connect " + row.machine;
    field("run-where").textContent = "Finish the setup for " + row.host + ". To see the command again, use the same settings in Add computer.";
    form.hidden = true;
    instructions.hidden = false;
    updateSetup();
    field("pair-result").focus();
  }
  field("pair-result").oninput = () => { field("pair-problem").textContent = ""; };
  field("pair-connect").onclick = async () => {
    const draft = request;
    if (!draft?.id || !online) return;
    field("pair-connect").disabled = true;
    try {
      await pairing.connect(draft.id);
      if (draft === request) field("pair-result").value = "";
    } catch (e) {
      if (draft === request) field("pair-problem").textContent = e.message;
    } finally {
      field("pair-connect").disabled = !pairing.enabled();
    }
  };

  function showDirectCommand() {
    if (!request || request.ssh) return;
    resetCopies();
    const installed = field("reconnect").checked;
    command.textContent = (installed ? "tether-term" : INSTALL + " && " + TOOL_PATH) + " " + request.args;
    command.scrollTop = 0;
    field("run-where").textContent = `On ${request.name}, paste this into a terminal in any folder. ` +
      (installed ? "Use this if tether-term is already on PATH. It skips installation."
        : "With uv and Zellij, this installs Tether from GitHub once for your account and starts only the connector.") +
      (loopback ? " This address only works on the server itself." : "");
  }
  direct.onchange = showDirectCommand;
  field("tool-path").textContent = TOOL_PATH;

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
  function resetCopies() {
    copyVersion++; // Ignore a late clipboard result, even if the same command is shown again.
    for (const [button, label] of copies) button.textContent = label;
  }
  for (const [button] of copies) {
    const code = field(button.dataset.copy);
    button.onclick = async () => {
      const text = code.textContent;
      if (!text || button.closest("[hidden]")) return;
      resetCopies();
      const version = copyVersion;
      try {
        await navigator.clipboard.writeText(text);
        if (version === copyVersion) button.textContent = "Copied";
      } catch {
        if (version !== copyVersion) return;
        button.textContent = "Select the command to copy manually";
        window.getSelection().selectAllChildren(code);
      }
    };
  }

  function progress() {
    const { name, ssh, create, projects, profiles } = request;
    const m = machines.find(m => m.name === name);
    if (!online) return ["waiting", "Connection lost. Rechecking…"];
    if (request.pair) {
      const state = pairing.progress(request, m);
      if (state) return state;
    }
    if (!m) return ["waiting", `Waiting for ${name}…`];
    if ((m.transport === "ssh") !== ssh) return ["issue", `A computer named ${name} connected another way. Choose Edit and use a different name.`];
    const allowed = m.projects || [];
    const missing = projects.filter(p => !allowed.includes(p)), extra = allowed.filter(p => !projects.includes(p));
    if (missing.length) return ["issue", `${name} connected, but these folders are missing: ${missing.join(", ")}. Check that it is running this command.`];
    const offered = m.claude_profiles || [];
    if (extra.length || (m.create && !create) || (m.manage && !request.manage) || offered.some(p => !profiles.includes(p))) {
      return ["issue", `${name} connected with access this command does not include. Stop its older connector, then run this command.`];
    }
    if (!m.reported) return ["waiting", `${name} connected. Checking sessions…`];
    if (m.error) return ["issue", `${name} connected. ${m.error}`];
    if (create && !m.create) return ["issue", `${name} connected, but new terminals are off. Check Zellij and the Tether version on that computer.`];
    if (request.manage && !offersManagement(m)) return ["issue", `${name} connected, but rename and end are unavailable. Update Tether on both computers and restart the connector with both options.`];
    if (profiles.length) {
      if (m.agent_options !== true) return ["issue", `${name} connected, but cannot confirm Claude profiles. Update Tether on the server and on ${name}, then restart the connector.`];
      const fix = providerFix(m, "claude");
      if (!m.providers?.includes("claude")) return ["issue", `${name} connected, but Claude Code is unavailable. ${providerNote(m, "claude")}${fix ? ` Open “${fix.title}” in Machines below.` : ""}`];
      const absent = profiles.filter(p => !offered.includes(p));
      if (absent.length) return ["issue", `${name} connected, but ${absent.join(", ")} ${absent.length === 1 ? "is" : "are"} missing from its Claude profiles. Check native Claude Code and the configuration directories on ${name}, then restart the connector.`];
    }
    if (projects.length && !m.providers?.length) return ["issue", `${name} connected, but no coding agent is available. Check the reasons in Machines below.`];
    if (projects.length) return ["ready", `${name} connected. Open Rooms to add an agent.`];
    return ["ready", m.sessions.some(s => !s.exited)
      ? `${name} connected. Open Terminals to view a session.`
      : `${name} connected. It has no open sessions yet. On ${name}, run zellij --session demo${create ? ", or choose New terminal in Terminals" : ""}.`];
  }

  function updateSetup() {
    pairing.terminals(machines);
    drawFirstStep();
    field("connection").textContent = !online
      ? "Connecting to Tether…" : machines.length ? `${machines.length} computer${machines.length === 1 ? "" : "s"} connected` : "Connect the computer where you run Zellij.";
    if (!request || form.hidden === false) return;
    if (request.pair) {
      const awaiting = pairing.awaiting(request.id);
      field("pair-finish").hidden = !awaiting;
      field("command-actions").hidden = command.hidden = !awaiting || request.resumed;
      field("run-where").hidden = !awaiting;
      if (!awaiting && online && pairing.enabled()) {
        command.textContent = field("pair-result").value = "";
      }
    }
    const [state, text] = progress();
    status.dataset.state = state;
    field("profile-version").hidden = request.pair || state !== "waiting" || !request.profiles.length;
    if (status.textContent !== text) status.textContent = text;
  }
  clearSetup();


  // ---------- list ----------
  const panels = [sidebar, picker].map(el => createPrompts(el, send, (machine, session, pane) => {
    open(machine, session, pane);
    if (onPicked) onPicked();
  }));
  const search = document.getElementById("find-session");
  const coverage = document.getElementById("input-coverage");
  const startTyping = createTypingDefault(preferenceChanged);
  const typingScope = field("typing-scope"), defaultScope = typingScope.textContent;
  // Ordinary connectors identify sessions by exact computer and name.
  // Include the saved pairing and managed identity when available.
  function destination(machine, session) {
    const m = hostFor(machine);
    const id = m?.sessions.find(s => s.name === session)?.manage_id;
    return { view: "terminals", session: itemKey("session", machine, m?.pair_id, session, id) };
  }
  const target = field("term-target");
  const linked = () => active && !current && address.current?.session;
  function sessionMatches(id) {
    return machines.flatMap(m => m.sessions.filter(s => destination(m.name, s.name).session === id)
      .map(s => ({ m, s })));
  }
  function lookup(id) {
    const hits = sessionMatches(id);
    return hits.length === 1 ? hits[0] : null;
  }
  function runnable(m, s) {
    return online && m.reported && !m.error && !s.exited && !s.changing && !management.changing(m.name, s.name);
  }
  function running(machine, session) {
    const hosts = machines.filter(m => m.name === machine);
    if (hosts.length !== 1) return false;
    const m = hosts[0], rows = m.sessions.filter(s => s.name === session);
    return rows.length === 1 && rows[0].exited === false && runnable(m, rows[0])
      && (rows[0].manage_id == null || !!identity(m, session));
  }
  function available(machine, session) {
    return progressKnown && !isProgress(machine, session) && running(machine, session);
  }
  // A connector can supply a generation even for sessions it does not manage.
  // A photo epoch, when advertised, also identifies a single registration.
  const registrationFields = ["generation", "pair_id", "photo_epoch", "transport"];
  function sameRegistration(target, m) {
    return registrationFields.every(k => (!m?.reported && m?.[k] == null) || target[k] === m?.[k]);
  }
  function sessionTarget(m, machine, session) {
    const target = { machine, session, identity: identity(m, session) };
    for (const k of registrationFields) target[k] = m?.[k];
    return target;
  }

  // Explicit typing choices, one for each verified target: computer, session,
  // identity, registration and Zellij tab. They last for this browser tab,
  // including a reload. A copied or newly opened tab gets a new viewer ID and
  // starts without them. A target seen to leave or change is forgotten.
  const choicesKey = "tether-terminal-typing";
  const remembered = new Map();
  try {
    const saved = JSON.parse(sessionStorage.getItem(choicesKey));
    if (reloading && saved?.viewer === viewer) {
      for (const [key, entry] of saved.entries) remembered.set(key, entry);
    }
    sessionStorage.removeItem(choicesKey);
  } catch {}
  function storeChoices() {
    try { sessionStorage.setItem(choicesKey, JSON.stringify({ viewer, entries: [...remembered] })); } catch {}
  }
  storeChoices();
  const choiceKey = (t, tab) => JSON.stringify([t.machine, t.session, t.identity ?? null,
    ...registrationFields.map(k => t[k] ?? null), tab?.id ?? ""]);
  const recall = (t, tab) => remembered.get(choiceKey(t, tab))?.on;
  function remember(t, tab, on) {
    const key = choiceKey(t, tab);
    if (remembered.get(key)?.on === on) return;
    remembered.delete(key);
    const target = { machine: t.machine, session: t.session, identity: t.identity };
    for (const k of registrationFields) target[k] = t[k];
    remembered.set(key, { target, on, tab: tab && { id: tab.id, name: tab.name } });
    if (remembered.size > 256) remembered.delete(remembered.keys().next().value);
    storeChoices();
  }
  // Only permission is ever withdrawn. An explicit off stays, so a return
  // cannot turn typing on by default.
  function forget(drop) {
    let changed = false;
    for (const [key, entry] of remembered) if (entry.on && drop(entry)) changed = remembered.delete(key);
    if (changed) storeChoices();
  }
  const sameSession = (target, machine, session) => target.machine === machine && target.session === session;
  const forgetSession = (machine, session) => forget(({ target }) => sameSession(target, machine, session));
  // Off anywhere in this session also declines the default for its other views.
  const declinedIn = t => [...remembered.values()].some(e => !e.on && sameSession(e.target, t.machine, t.session)
    && sameIdentity(e.target.identity, t.identity) && registrationFields.every(k => e.target[k] === t[k]));
  // A preview (Git prompt, photo, pane, resumed session) never stores a choice.
  function keepChoice(on) {
    if (current && lastOpen && (current.roomTab || lastOpen.selected)) {
      remember(lastOpen, current.roomTab?.tab || current.tab, on);
    }
  }

  // The URL is the only source of a destination. Keep just enough about
  // this tab's previous view to reject a replacement and restore its opt-in.
  const reloadKey = "tether-terminal-reload";
  // Only a local click can set "manual". A default grant still depends on
  // the saved preference, including before a delayed storage event arrives.
  function typingChoice(choice) {
    if (choice === "manual") return choice;
    return choice === "default" && startTyping() ? choice : "off";
  }

  function restoreReload() {
    const key = linked();
    let saved;
    try {
      saved = JSON.parse(sessionStorage.getItem(reloadKey));
      sessionStorage.removeItem(reloadKey);
    } catch {}
    if (!reloading || !sessionLink) return;
    if (saved?.viewer !== viewer || saved.key !== key) saved = null;
    if (saved?.blocked) {
      sessionLink = null;
      return;
    }
    sessionLink.reload = true;
    sessionLink.target = saved?.target;
    sessionLink.choice = saved?.target ? typingChoice(saved.choice ?? (saved.typing === true ? "default" : "off")) : "off";
  }

  function saveReload() {
    const key = address.current?.session;
    if (!active || !key || address.waiting) return;
    const saved = { viewer, key };
    if (lastOpen?.selected && !management.confirming()) {
      // Never serialize the stream, draft or controls along with the identity.
      const { machine, session, identity } = lastOpen;
      saved.target = { machine, session, identity };
      if (lastOpen.tab) saved.target.tabId = lastOpen.tab.id;
      for (const k of registrationFields) saved.target[k] = lastOpen[k];
      saved.choice = lastOpen.remembered ? typingChoice(lastOpen.choice) : "off";
    } else if (sessionLink) {
      saved.target = sessionLink.target;
      saved.choice = typingChoice(sessionLink.choice);
    } else {
      // A failed or retired choice, Git inspection, photo or resumed session.
      saved.blocked = true;
    }
    try { sessionStorage.setItem(reloadKey, JSON.stringify(saved)); } catch {}
  }

  // Remember the first live match even on a passive preview. Once its own
  // computer reports it gone, a later namesake cannot revive this visit.
  function resolveLink() {
    if (!sessionLink || !online) return;
    const { route, hash, target, reload, choice } = sessionLink;
    if (address.current !== route || address.waiting || location.hash !== hash || linked() !== route.session) {
      sessionLink = null;
      return;
    }
    if (target) {
      const hosts = machines.filter(m => m.name === target.machine);
      const m = hosts[0];
      if (hosts.length > 1 || m?.error || !sameRegistration(target, m)
        || (progressKnown && isProgress(target.machine, target.session))) {
        sessionLink = null;
        return;
      }
      if (!m?.reported) return;
    }
    const hits = sessionMatches(route.session);
    if (!hits.length && !target) return; // no inventory has identified this computer yet
    if (hits.length !== 1) {
      sessionLink = null;
      return;
    }
    const [{ m, s }] = hits;
    if (!m.reported && !m.error) return;
    if (!running(m.name, s.name) || (progressKnown && isProgress(m.name, s.name))
      || (target && (target.machine !== m.name || target.session !== s.name
        || !sameIdentity(target.identity, identity(m, s.name))))) {
      sessionLink = null;
      return;
    }
    sessionLink.target ||= sessionTarget(m, m.name, s.name);
    if (reload && progressKnown && !document.hidden) {
      const id = sessionLink.target.tabId;
      const tab = id && terminalTabs(m, s.name).tabs.find(t => t.id === id);
      if (id && !tab) {
        if (waitingForTabs(m, s.name)) return;
        sessionLink = null;
        return;
      }
      open(m.name, s.name, null, null, { selected: true, reload: true, choice, tab });
    }
  }

  function drawTarget() {
    const id = linked();
    target.hidden = !id;
    if (!id) return;
    const hit = lookup(id);
    const ready = hit && runnable(hit.m, hit.s);
    const message = !online ? "Waiting for the server." : !hit ? "This session is unavailable. It may have ended or its computer is offline."
      : hit.s.exited ? "This session has exited. It was not resumed."
      : !ready ? "This session is unavailable. Wait for the computer to report it again."
      : isProgress(hit.m.name, hit.s.name) ? "Agent progress opens view only."
      : running(hit.m.name, hit.s.name) && (recall(sessionTarget(hit.m, hit.m.name, hit.s.name))
        ?? (startTyping() && !declinedIn(sessionTarget(hit.m, hit.m.name, hit.s.name))))
        ? "Open to start typing once the session is verified."
      : "Opens view only.";
    const name = hit ? hit.s.name + " on " + hit.m.name : "Linked session";
    const stamp = JSON.stringify([id, name, message]);
    if (target.dataset.key === stamp) return hit;
    target.dataset.key = stamp;
    const label = node("div");
    label.append(node("strong", name), node("small", message));
    target.replaceChildren(label);
    if (ready) target.append(button("Open", () => {
      if (linked() === id) choose(hit.m.name, hit.s.name);
    }, "term-btn"));
    target.append(linkTo(node("a", "All sessions"), { view: "terminals" }, () => navigate("terminals")));
    emptyEl.scrollTop = 0;
    return hit;
  }
  const desktop = matchMedia("(hover: hover) and (pointer: fine) and (min-width: 721px)");
  function choose(machine, session) {
    if (!active || document.hidden) return;
    if (linked() === destination(machine, session).session) {
      const hit = lookup(linked());
      if (!hit || !runnable(hit.m, hit.s)) return;
    }
    open(machine, session, null, null, { selected: true });
    onPicked?.();
  }
  // Keep the same shortcuts alongside the heading, inside the focus boundary
  // in full screen. In Rooms the standalone tools stay in the hidden picker.
  const heading = field("term-heading"), title = field("session-title"), badge = field("term-current");
  const bar = openEl.querySelector(".term-bar"), controls = bar.querySelector(".term-controls");
  const menu = more.querySelector(".term-menu");
  // Full screen hides the top bar, so the limits travel with the heading.
  const limits = document.getElementById("quota-open"), pill = document.getElementById("status-pill");
  function placeHeading() {
    if (openEl.hasAttribute("data-full")) openEl.prepend(heading);
    else title.after(heading);
  }
  function placeLimits() {
    if (!limits) return;
    if (!openEl.hasAttribute("data-full")) pill.before(limits);
    else (current?.roomTab ? bar : heading).append(limits);
  }
  // A phone heading has no room for the star beside a long name.
  const focusStar = field("focus-star"), narrow = matchMedia("(max-width: 720px)");
  function placeStar(open) {
    if (open && narrow.matches) menu.append(focusStar);
    else badge.after(focusStar);
  }
  narrow.addEventListener("change", () => placeStar(!!current && !current.roomTab));
  function standaloneTools(open) {
    const filters = field("session-filters"), pref = field("typing-default");
    title.hidden = open;
    badge.hidden = !open;
    openEl.setAttribute("aria-labelledby", open ? badge.id : nameEl.id);
    if (open) {
      field("term-session").textContent = current.session;
      field("term-machine").textContent = current.machine;
      badge.title = current.session + " on " + current.machine;
      badge.setAttribute("aria-label", badge.title);
      placeHeading();
      bar.prepend(typeBtn);
      menu.prepend(pref);
      placeStar(true);
    } else {
      placeStar(false);
      controls.before(typeBtn);
      filters.before(heading);
      filters.append(pref);
    }
    placeLimits();
    drawQuota();
  }
  search.addEventListener("input", renderPicker);
  const stars = createStars(() => {
    if (!stars.list().length && starredOnly.getAttribute("aria-pressed") === "true") {
      starredOnly.setAttribute("aria-pressed", "false");
      if (active && address.current?.filter === "starred") address.replace({ view: "terminals" });
    }
    renderPicker();
    shortcuts.draw();
  });
  const shortcuts = createShortcuts({
    stars, available, current: () => current?.roomTab ? null : current, machines: () => machines,
    choose, destination, go: to => address.go(to), onPicked,
  });
  const starredOnly = document.getElementById("starred-only");
  const browser = createSessionBrowser({
    stars, redraw: renderPicker, go: to => address.go(to),
    change() {
      if ((current && !current.roomTab) || linked() || address.current?.filter === "starred") {
        sessionLink = null;
        address.push({ view: "terminals" });
      }
      search.value = "";
      starredOnly.setAttribute("aria-pressed", "false");
      if (current && !current.roomTab) close();
      else renderList();
    },
  });
  starredOnly.addEventListener("click", () => {
    const show = starredOnly.getAttribute("aria-pressed") !== "true";
    starredOnly.setAttribute("aria-pressed", String(show));
    address.push({ view: "terminals", filter: show ? "starred" : null });
    renderPicker();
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
  // The prompt panel stays mounted so a live update cannot erase an answer.
  function replaceRows(list, rows) {
    const held = list.contains(document.activeElement) && document.activeElement.getAttribute("aria-label");
    while (list.childElementCount > 1) list.lastElementChild.remove();
    list.append(...rows);
    if (held && !list.contains(document.activeElement)) {
      [...list.querySelectorAll("button,a")].find(b => b.getAttribute("aria-label") === held)?.focus({ preventScroll: true });
    }
  }

  function roomButton(b, machine, session, tab) {
    const label = roomLabel(hostFor(machine), session, tab);
    if (b.textContent !== label) b.textContent = label;
    b.disabled = !available(machine, session);
    b.setAttribute("aria-label", label + " for " + session + " on " + machine);
  }

  function sessionRow(m, s, global, query) {
    const li = node("li", null, "term-row");
    const to = destination(m.name, s.name);
    const changing = management.changing(m.name, s.name);
    const item = changing ? node("button") : linkTo(node("a"), to, () => {
      if (item.isConnected) choose(m.name, s.name);
    });
    item.className = "term-item";
    if ((current && current.machine === m.name && current.session === s.name) || linked() === to.session) {
      item.classList.add("active");
      item.setAttribute("aria-current", "true");
    }
    li.title = s.name + " on " + m.name;
    item.setAttribute("aria-label", "Open " + li.title);
    const name = node("span", s.name, "term-item-name"), sub = node("span", null, "term-item-sub");
    item.append(name);
    if (global) item.append(node("span", m.name, "term-item-machine"));
    item.append(sub);
    const progress = isProgress(m.name, s.name);
    if (changing) {
      item.disabled = true;
      sub.textContent = "Waiting for confirmation";
    } else if (s.exited) {
      sub.textContent = "Exited · Open to resume";
      item.classList.add("exited");
    } else {
      const tabs = s.tabs || [];
      let preview = tabs;
      if (query) {
        const words = query.split(/\s+/);
        const hit = tab => words.some(word => tab.toLowerCase().includes(word));
        preview = [...tabs].sort((a, b) => Number(hit(b)) - Number(hit(a)));
      }
      const labels = preview.slice(0, 2);
      if (s.manage_id && identity(m, s.name) && !progress) labels.push("Rename or end in More");
      sub.append(node("span", labels.join(" · ") || "Running"));
      if (tabs.length > 2) sub.append(node("small", "+" + (tabs.length - 2), "term-tab-count"));
    }
    item.setAttribute("aria-description", sub.textContent);
    li.append(item);
    if (!progress) {
      if (!s.exited) {
        const room = button("", () => {
          if (room.isConnected) onRoom(m.name, s.name);
        }, "term-btn term-room");
        roomButton(room, m.name, s.name);
        li.append(room);
        const label = !changing && chatLabel?.(m, s.name);
        if (label) {
          const join = button(label, () => {
            if (join.isConnected) onChat(m.name, s.name);
          }, "term-btn term-room term-join");
          join.setAttribute("aria-label", label + " for " + li.title);
          join.disabled = room.disabled;
          li.append(join);
        }
      }
      const star = button("", () => stars.toggle(m.name, s.name), "term-btn term-star");
      star.disabled = changing;
      showStar(star, stars.has(m.name, s.name), m.name, s.name);
      li.append(star);
    }
    return li;
  }

  function emptyMessage(m) {
    if (!m) return online ? "Your sessions will appear here once a computer connects." : "Waiting for the server…";
    if (m.error) return m.error;
    if (m.reported === false) return "Checking sessions on " + m.name + "…";
    if (!m.sessions.length) return m.create ? "No sessions yet. Choose New terminal to start one."
      : "Start a session here with zellij --session demo.";
  }

  function renderPicker() {
    const link = drawTarget();
    const query = search.value.trim().toLowerCase();
    const onlyStars = starredOnly.getAttribute("aria-pressed") === "true";
    starredOnly.hidden = !stars.list().length && !onlyStars;
    search.hidden = !machines.length && !query && starredOnly.hidden;
    const { selected, global, rows } = browser.pick(machines, query, onlyStars, link, !!current);
    const items = rows.map(({ m, s, saved }) => saved ? savedRow(saved) : sessionRow(m, s, global, query));
    const message = global ? !rows.length && "No matching sessions. Try a different name." : emptyMessage(selected);
    if (message) items.unshift(node("li", message, "term-none"));
    replaceRows(picker, items);
  }

  function drawFirstStep() {
    const first = field("term-first"), action = first.querySelector("button");
    const any = machines.some(m => !m.error && m.reported && m.sessions.length);
    const create = machines.some(m => m.create && !m.error);
    const target = !machines.length ? "connect-machine" : any ? "find-session" : create ? "new-terminal" : "nav-machines";
    first.querySelector("p").textContent = !machines.length ? "Connect the computer where you run Zellij."
      : any ? "No starred terminals. Choose ☆ beside a session to keep it here."
      : create ? "No starred terminals. Start a terminal, then choose ☆ beside it." : "Check your computer and start a session in Zellij.";
    action.textContent = any ? "Find a session" : field(target).textContent;
    action.onclick = () => {
      onPicked?.();
      if (any) search.focus();
      else field(target).click();
    };
  }

  function renderList() {
    shortcuts.draw();
    coverage.textContent = promptCoverage(machines, online);
    drawCreate();
    updateSetup();
    for (const update of panels) update(machines);
    renderPicker();
    drawMore();
  }

  // ---------- new terminal ----------
  // One request at a time. It is never sent again by itself: after a lost
  // answer the session may exist, so the user checks the list first.
  const dialog = field("create-dialog"), choice = field("create-machine");
  const createStatus = field("create-status"), createNotice = field("create-notice");
  let createOffer = null;
  let creating = null; // {request, machine, place, current, timer}
  let outcome = ""; // why the last try in this dialog did not open a session
  let unsure = false; // that session may exist, so this dialog offers no retry
  let picked = ""; // the chosen computer, kept to notice when it leaves
  const hostFor = name => machines.find(m => m.name === name);
  const management = createManagement({
    send, inRoom, host: hostFor, current: () => current?.roomTab ? null : current, creating: () => !!creating, redraw: renderList,
    refreshList: () => online && send("term_list", {}),
    prepare() {
      setFull(false);
      if (lastOpen) lastOpen.choice = "off";
      if (current) forgetSession(current.machine, current.session);
      if (typing) setTyping(false);
    },
    detach: detachForChange,
  });
  const photos = createPhotos({
    send, machines: () => machines, online: () => online, current: () => current,
    epoch: name => hostFor(name)?.photo_epoch, progress: isProgress,
    changing: management.changing, typing: canType, opening: () => !!opening,
    insert: sendInput,
    open(target) {
      showView("terminals");
      open(target.machine, target.session, null, null, { photoSelection: target.epoch });
    },
  });

  function detachForChange() {
    if (current.roomTab) current.roomTab.detach("Choose a terminal to view it.");
    else close();
  }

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
    field("create-submit").disabled = !!creating || !online || !picked || management.busy();
    field("create-submit").textContent = creating ? "Creating…" : "Create terminal";
    field("create-cancel").textContent = creating || unsure ? "Close" : "Cancel";
    createStatus.textContent = creating ? `Waiting for ${creating.machine}…` : management.busy()
      ? "Wait for the pending terminal change to finish." : none ? "" : outcome;
  }
  function showCreate() {
    if (dialog.open) return;
    if (!creating) {
      outcome = "";
      const m = hostFor(browser.preferred);
      picked = m?.create && !m.error && !linked() ? m.name : "";
      unsure = false;
    }
    clearNotice();
    dialog.showModal();
    drawCreate();
  }
  function clearNotice() {
    createOffer = null;
    createNotice.replaceChildren();
    createNotice.hidden = true;
  }
  function notify(text, target, origin) {
    clearNotice();
    createOffer = target;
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
    management.update();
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
    if (here) openLive(p.machine, p.session, null, done.place, { fresh: true, wantsTyping: done.wantsTyping });
    else notify(`${p.session} is ready on ${p.machine}.`, p, done.place);
  }
  field("create-form").addEventListener("submit", event => {
    event.preventDefault();
    if (creating || management.busy() || !online || !picked) return;
    outcome = "";
    const request = requestId();
    // The server answers within 30 seconds. This covers a lost answer.
    creating = { request, machine: picked, place: place(), current, wantsTyping: startTyping(), timer: setTimeout(lostCreate, 40000) };
    management.update();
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

  // ---------- terminal ----------
  const clipboard = createTerminalText({
    current: () => current, typing: canType, sendInput, desktop, history: () => historyView,
    // The connector confirmed this tab when it opened this stream.
    verifiedTab: () => {
      const tab = current?.roomTab?.tab || current?.tab;
      return tab?.id ? { name: tab.name, key: JSON.stringify([tabKey(current), tab.id, tab.name]) } : null;
    },
  });
  const inventory = t => terminalTabs(hostFor(t.machine), t.session);
  const tabKey = t => JSON.stringify([t.machine, t.session, t.identity, ...registrationFields.map(k => t[k])]);
  const listed = t => inventory(t).tabs.some(tab => sameTab(tab, t.tab));
  // A poll can return session names but no tab metadata. A real list
  // without our ID, a renamed tab or a disabled row is a different case.
  function waitingForTabs(m, session, name) {
    const row = m?.sessions.find(s => s.name === session);
    return m?.room_tabs === true && row && !("session_tabs" in row) && !row.room_tabs?.length
      && (!name || !row.tabs?.length || row.tabs.includes(name));
  }
  const tabs = createTerminalTabs({
    current: () => active && current && !current.roomTab && !current.progress && (lastOpen?.selected || current.tab)
      && !document.hidden && available(current.machine, current.session) && !management.confirming()
      && sameRegistration(current, hostFor(current.machine))
      && sameIdentity(current.identity, identity(hostFor(current.machine), current.session)) ? current : null,
    inventory, send, notify,
    select(tab) {
      if (!tab) tabChoices.delete(tabKey(current));
      open(current.machine, current.session, null, null, {
        selected: true, switching: true, tab, choice: lastOpen?.choice ?? "off",
      });
    },
  });
  function sendInput(data) {
    if (online && !document.hidden && canType() && current?.stream && !current.progress
      && (!lastOpen?.selected || eligible(true))) {
      return send("term_input", { stream: current.stream, data });
    }
  }

  function drawKeys() {
    // Reserve the strip for the first Room fit. Shrinking the grid when the
    // pin is confirmed can drop rows from the first alternate-screen write.
    keysEl.hidden = !current || current.progress || (!current.roomTab && !typing);
    keysEl.style.visibility = current?.stream ? "" : "hidden";
    const locked = !current?.stream || !canType();
    keysEl.setAttribute("aria-disabled", String(locked));
    for (const key of keysEl.children) key.disabled = locked;
  }

  function setReading(on) {
    reading = on;
    term.options.disableStdin = !canType();
    line.readOnly = !canType();
    keysEl.inert = on;
    drawKeys();
    clipboard.update();
    photos.update();
    drawSend();
  }

  function guardScroll() {
    document.documentElement.toggleAttribute("data-terminal-scroll", !!historyView && !!current?.stream && !document.hidden
      && Math.abs((viewport?.scale ?? 1) - 1) <= 0.01);
  }

  function dropHistory() {
    historyView?.dispose();
    historyView = null;
    guardScroll();
  }

  function startTerm(owner) {
    const phone = window.matchMedia("(max-width: 720px)").matches;
    term = new window.Terminal({
      fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace',
      fontSize: phone ? 12 : 13,
      cursorBlink: true,
      macOptionClickForcesSelection: true,
      disableStdin: true,
      scrollback: 2000,
      theme: {
        background: "#0b0d11", foreground: "#e6e8ec",
        selectionBackground: "#92e6c1", selectionForeground: "#0b0d11",
      },
    });
    fit = new window.FitAddon.FitAddon();
    term.loadAddon(fit);
    term.open(screenEl);
    clipboard.attach(term, owner);
    // Keep the ordinary desktop write path free of screen scans.
    if (phone || navigator.maxTouchPoints || matchMedia("(any-pointer: coarse)").matches) {
      const view = term;
      historyView = attachTerminalHistory(view, {
        active: () => current === owner && term === view && !!owner.stream && !document.hidden,
        remote: () => typing && !owner.tab && !owner.roomTab && !owner.progress,
        reading: setReading,
      });
    }
    term.onData(data => { if (current === owner) sendInput(data); });
  }
  function scheduleFit() {
    clearTimeout(resizeTimer);
    if (current && !document.hidden) resizeTimer = setTimeout(() => refit(true), 120);
  }
  new ResizeObserver(scheduleFit).observe(screenEl);

  function refit(retry = false) {
    if (!term || openEl.hidden || document.hidden || current?.paused) return;
    fitMenu();
    try {
      // The fit addon otherwise accepts a 2 by 1 grid during a keyboard
      // transition. The relay can't display fewer than 10 by 5 cells.
      const proposed = fit.proposeDimensions();
      if (!screenEl.clientHeight || !screenEl.clientWidth || !(proposed?.cols >= 10 && proposed.rows >= 5)) {
        if (retry) resizeTimer = setTimeout(refit, 300);
        return;
      }
      term.resize(proposed.cols, proposed.rows);
      // The grid can be unchanged after the browser discarded its pixels.
      term.refresh(0, term.rows - 1);
    } catch (_) {
      if (retry) resizeTimer = setTimeout(refit, 300);
      return;
    }
    const size = `${term.rows}x${term.cols}`;
    if (size !== lastSize && current && current.stream) {
      send("term_resize", { stream: current.stream, rows: term.rows, cols: term.cols });
      lastSize = size;
    }
    if (current?.stream && (lastOpen?.selected || current.roomTab)) applyChoice();
  }

  function eligible(manual = false) {
    // A confirmed create and open can precede the first inventory row.
    // Allow a tap on that live stream, but never restore from a receipt.
    const fresh = manual && current?.fresh && progressKnown
      && !hostFor(current.machine)?.sessions.some(s => s.name === current.session);
    return active && !document.hidden && !hiddenViewer && !address.waiting && lastOpen?.selected && !lastOpen.waitForOutput && current?.stream
      && !current.progress && !current.roomTab && !management.confirming()
      && (fresh || available(current.machine, current.session)) && sameRegistration(lastOpen, hostFor(current.machine))
      && sameIdentity(lastOpen.identity, identity(hostFor(current.machine), current.session))
      && (!current.tab || listed(current)) && screenEl.clientWidth > 0 && screenEl.clientHeight > 0;
  }

  // A room view restores only an explicit choice for its exact saved tab.
  function roomEligible() {
    return !!current?.roomTab && !document.hidden && !address.waiting && !lastOpen?.waitForOutput && !!current.stream
      && !current.progress && progressKnown && !management.confirming() && current.roomTab.valid()
      && sameRegistration(lastOpen, hostFor(current.machine))
      && sameIdentity(lastOpen.identity, identity(hostFor(current.machine), current.session));
  }

  // Typing is wanted here but not granted yet, so the button says it is paused.
  function wanted() {
    if (!current || current.progress || !lastOpen) return false;
    if (current.roomTab) return recall(lastOpen, current.roomTab.tab) === true;
    return !!lastOpen.selected && (!!current.keepTyping || typingChoice(lastOpen.choice) !== "off");
  }

  function drawType() {
    const paused = !typing && wanted();
    const label = typing ? "Typing on" : paused ? "Typing paused" : "Typing off";
    const action = typing ? "Turn typing off for this session"
      : paused ? "Waiting to verify this terminal. Select to keep typing off"
      : "Turn typing on for this session";
    if (typeBtn.textContent !== label) typeBtn.textContent = label;
    typeBtn.title = action;
    typeBtn.setAttribute("aria-description", action);
    typeBtn.setAttribute("aria-pressed", String(typing));
    typeBtn.classList.toggle("on", typing);
    typeBtn.classList.toggle("paused", paused);
    // A paused choice can always be turned off.
    typeBtn.disabled = !typing && !paused && !ready;
  }

  // The stream, inventory and room snapshot can arrive in any order. Only
  // the original choice or a local action on a verified stream can opt in.
  function applyChoice() {
    if (roomEligible()) {
      ready = true;
      if (!typing && wanted()) setTyping(true, true);
      return drawType();
    }
    if (!eligible()) return drawType();
    ready = true;
    if (!lastOpen.remembered) {
      lastOpen.remembered = true;
      shortcuts.remember(current.machine, current.session);
    }
    lastOpen.choice = typingChoice(lastOpen.choice);
    if ((lastOpen.choice !== "off" || current.keepTyping) && !typing) setTyping(true, true);
    current.keepTyping = false;
    drawType();
  }

  function preferenceChanged(on, local) {
    if (!on) {
      if (current) current.keepTyping = false;
      if (sessionLink) sessionLink.choice = "off";
      if (lastOpen) lastOpen.choice = "off";
      if (creating) creating.wantsTyping = false;
      forget(entry => entry.on);
    } else if (local && eligible()) {
      lastOpen.choice = "default";
      if (recall(lastOpen, current.tab) === false) remember(lastOpen, current.tab, true);
      applyChoice();
    }
    drawType();
    drawTarget();
  }

  function setTyping(on, automatic = false) {
    if (on && (!online || document.hidden || !current?.stream || current.progress || lastOpen?.waitForOutput)) return;
    historyView?.back();
    if (on && !send("term_typing", { stream: current.stream, on })) return;
    // A late progress announcement must also revoke the relay's existing grant.
    const revoke = typing && !on;
    typing = on;
    clipboard.update();
    photos.update();
    // Follow an explicit choice to a tab it was carried to.
    if (on && lastOpen?.choice === "manual") keepChoice(true);
    drawType();
    drawKeys();
    line.readOnly = !on;
    textForm.hidden = !on && !line.value;
    drawNote();
    drawSend();
    if (current?.stream && revoke) {
      send("term_typing", { stream: current.stream, on });
    }
    // A delayed grant must not take focus from another control. Only an
    // explicit tap should bring up a phone keyboard.
    const focus = lastOpen?.refocus && document.activeElement === document.body
      || (!current?.again && document.activeElement === openEl);
    if (on && (!automatic || (desktop.matches && focus && !more.open))) {
      if (matchMedia("(pointer: coarse)").matches && line.offsetWidth) line.focus();
      else term?.focus();
    }
    // Keep xterm's own focus reports muted during the automatic focus change.
    if (term) term.options.disableStdin = !on;
    setTimeout(refit, 0);
  }

  function drawNote() {
    if (!current) return;
    noteEl.toggleAttribute("data-tab", !!(current.tab && current.stream));
    if (!current.roomTab && !current.stream) {
      // Once an open fails or closes, leave the server's explanation in place.
      if (lastOpen) noteEl.textContent = current.tab ? "Verifying tab…" : current.again ? "Reconnecting…" : "Opening…";
      return;
    }
    const label = current.roomTab?.label || (current.progress ? "Agent progress" : "");
    const position = current.tab && inventory(current).tabs.findIndex(tab => sameTab(tab, current.tab)) + 1;
    const paused = !typing && wanted();
    const note = [label, typing ? "" : paused ? "Typing paused" : "View only", position ? "Tab " + position : "", current.tab?.name,
      current.again && !typing && !paused ? "Opened again, typing is off" : ""].filter(Boolean).join(" · ");
    if (noteEl.textContent !== note) noteEl.textContent = note;
  }

  // Text goes out only with Send, and never presses Enter by itself. Control
  // characters in pasted text are dropped, so it cannot carry a key press.
  function drawSend() {
    sendBtn.disabled = !canType() || !current?.stream || !line.value;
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
    if (!retryBtn.hidden) retryBtn.disabled = !canRetry();
    management.update();
    photos.update();
    tabs.update();
    if (current && !current.roomTab && !current.progress) {
      roomButton(roomBtn, current.machine, current.session, current.tab);
      if (current.tab && !current.stream) roomBtn.disabled = true;
    }
    const join = current && !current.progress && !current.pane && (!current.tab || current.stream)
      && chatLabel?.(hostFor(current.machine), current.session, current.roomTab, current.tab);
    joinBtn.hidden = !join;
    if (join) {
      joinBtn.textContent = join;
      joinBtn.disabled = !online;
    }
    if (!field("start-typing").disabled) typingScope.textContent = eligible()
      ? "Check to enable typing here now and when you return or choose a running session."
      : defaultScope;
    const live = !!current && !current.progress && machines.some(m => m.name === current.machine && !m.error
      && m.sessions.some(s => s.name === current.session && !s.exited));
    const command = live && !current.roomTab ? attachCommand(current.session) : "";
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
  function fitMenu() {
    if (!more.open) return;
    const top = more.querySelector(".term-menu").getBoundingClientRect().top;
    const bottom = viewport ? viewport.offsetTop + viewport.height : innerHeight;
    more.style.setProperty("--menu-space", Math.max(80, bottom - top - 10) + "px");
  }
  more.addEventListener("toggle", fitMenu);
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

  // Follow the space above a phone keyboard even outside full screen. Leave
  // pinch zoom to the browser. Move the same buttons so there is one action
  // and one keyboard stop for each, including in the compact toolbar.
  let covered = [];
  const viewport = window.visualViewport, layout = field("layout");
  function fitViewport() {
    guardScroll();
    const standalone = active && current && !current.roomTab && !openEl.hidden;
    const full = "full" in openEl.dataset;
    const visual = visibleViewport();
    const height = visual?.height ?? innerHeight;
    const keyboard = standalone && !full && visual && height < innerHeight;
    layout.toggleAttribute("data-term-viewport", !!keyboard);
    if (keyboard) {
      layout.style.setProperty("--term-height", height + "px");
      layout.style.setProperty("--term-top", visual.top + "px");
    }
    openEl.style.height = full && visual ? height + "px" : "";
    openEl.style.top = full && visual ? visual.top + "px" : "";
    const compact = !!standalone && height <= 520 && !desktop.matches;
    if (compact !== openEl.hasAttribute("data-compact")) {
      openEl.toggleAttribute("data-compact", compact);
      const extras = [field("term-photo"), roomBtn, joinBtn];
      if (compact) menu.prepend(closeBtn, ...extras);
      else {
        controls.before(...extras);
        more.before(closeBtn);
      }
    }
    fitMenu();
    scheduleFit();
  }
  window.addEventListener("resize", fitViewport);
  window.addEventListener("pageshow", fitViewport);
  window.addEventListener("focus", fitViewport);
  viewport?.addEventListener("resize", fitViewport);
  viewport?.addEventListener("scroll", fitViewport);
  function setFull(on) {
    if (on === "full" in openEl.dataset) return;
    openEl.toggleAttribute("data-full", on);
    if (current?.roomTab) closeBtn.hidden = !on;
    else if (current) placeHeading();
    placeLimits();
    fullBtn.setAttribute("aria-pressed", String(on));
    fullBtn.textContent = on ? "Exit full screen" : "Full screen";
    more.open = false;
    for (const item of covered) item.inert = false;
    covered = [];
    if (on) for (let at = openEl; at !== document.body; at = at.parentElement) {
      for (const other of at.parentElement.children) if (other !== at && !["photo-dialog", "term-clipboard", "quota-dialog"].includes(other.id) && !other.inert) {
        other.inert = true;
        covered.push(other);
      }
    }
    fitViewport();
    setTimeout(refit, 0);
  }
  fullBtn.addEventListener("click", () => {
    setFull(!("full" in openEl.dataset));
    fullBtn.focus({ preventScroll: true });
  });
  // Escape belongs to the program while typing in the terminal.
  openEl.addEventListener("keydown", event => {
    if (event.key !== "Escape" || event.isComposing || event.target.closest("dialog") || !("full" in openEl.dataset) || (typing && screenEl.contains(event.target))) return;
    event.preventDefault();
    setFull(false);
    fullBtn.focus({ preventScroll: true });
  }, true);

  function endView(message) {
    cancelHiddenViewer();
    clearTimeout(streamTimer);
    if (current.tab) tabChoices.delete(tabKey(current));
    current.stream = null;
    dropHistory();
    current.keepTyping = false;
    lastOpen = null;
    if (current.roomTab) return current.roomTab.detach(message);
    badge.removeAttribute("aria-current");
    shortcuts.draw();
    line.value = "";
    ready = false;
    setTyping(false);
    drawMore();
    noteEl.textContent = message;
    interrupted(message);
  }

  function interrupted(message = "", retry = false) {
    field("term-status").textContent = message;
    interruption.hidden = !message;
    retryBtn.hidden = !retry;
    retryBtn.disabled = !retry || !canRetry();
  }

  function canRetry() {
    if (!current || !lastOpen || document.hidden || !online || !progressKnown
      || address.waiting || management.confirming()) return false;
    const { machine, session, tab, roomTab } = current;
    const m = hostFor(machine);
    if (!sameRegistration(lastOpen, m) || !sameIdentity(lastOpen.identity, identity(m, session))) return false;
    if (roomTab) return roomTab.valid();
    return active && running(machine, session) && current.progress === isProgress(machine, session)
      && (!tab || listed(current));
  }

  retryBtn.addEventListener("click", () => {
    if (retryBtn.hidden || !canRetry()) return;
    interrupted("Reconnecting…");
    if (opening) {
      // No stream ID to close. Only a new socket isolates a late term_error.
      lastOpen.timedOut = false;
      return reconnect();
    }
    pauseViewer();
    current.paused = false;
    current.failure = "";
    fitViewport();
    requestOpen();
  });

  // A refusal must not discard an unsent line or start an automatic loop.
  function openFailed(message) {
    if (!lastOpen?.selected && !current.roomTab) return endView(message);
    current.stream = null;
    current.failure = message;
    lastOpen.waitForOutput = true;
    pauseViewer();
  }

  function waitForOutput() {
    const owner = current;
    interrupted(current.again ? "Reconnected. Waiting for terminal output…" : "Waiting for terminal output…");
    streamTimer = setTimeout(() => {
      if (current !== owner || !owner.stream || owner.received || document.hidden) return;
      // A quiet PTY may already have received input. Leave it attached and
      // allow a late first write to confirm it, but stop accepting blind input.
      lastOpen.waitForOutput = true;
      ready = false;
      setTyping(false);
      interrupted("No output yet. Typing paused. Check before retyping.", true);
    }, 8000);
  }

  function waitForOpen() {
    const owner = current;
    clearTimeout(streamTimer);
    streamTimer = setTimeout(() => {
      if (current !== owner || !lastOpen || !opening || owner.stream || document.hidden) return;
      if (lastOpen.timedOut) return interrupted("Terminal connection not confirmed.", true);
      lastOpen.timedOut = true;
      reconnect();
    }, 15000);
  }

  // term_error carries no target. Wait for the previous reply before opening
  // the latest choice, even if the user switched back to the same name.
  function requestOpen() {
    if (!current || current.paused || !lastOpen || current.stream || document.hidden) return;
    interrupted(current.again ? "Reconnecting… Typing paused." : "Opening terminal…");
    waitForOpen();
    if (opening) return;
    const { machine, session } = current;
    if (current.tab && !listed(current)) {
      return endView("This tab is unavailable. Choose another in Tabs.");
    }
    opening = current;
    lastSize = `${term.rows}x${term.cols}`;
    const selection = current.photoSelection ? { photo_epoch: current.photoSelection } : {};
    const tab = current.roomTab?.tab || current.tab;
    const standalone = current.tab && inventory(current).standalone;
    const remember = lastOpen?.selected && !tab && !current.roomTab && !current.progress;
    const binding = current.identity || (lastOpen?.selected && current.generation ? { generation: current.generation } : {});
    if (send(tab ? "term_open_tab" : "term_open", { machine, session, ...binding, ...selection,
      ...tab ? { tab } : {}, ...standalone ? { standalone: true } : {}, ...remember ? { viewer } : {},
      rows: term.rows, cols: term.cols })) return;
    opening = null;
    clearTimeout(streamTimer);
    noteEl.textContent = "Offline. Reconnecting…";
    interrupted(noteEl.textContent);
  }

  function open(machine, session, pane, roomTab, { again, photoSelection, selected, fresh, reload, switching, tab,
    wantsTyping = startTyping(), choice = wantsTyping ? "default" : "off" } = {}) {
    if (management.changing(machine, session)) return;
    const progress = roomTab?.progress || isProgress(machine, session);
    if (roomTab && (roomTab.progress ? !!roomTab.tab : !roomTab.tab || progress)) return;
    const m = hostFor(machine);
    const target = sessionTarget(m, machine, session);
    if (selected && lastOpen?.selected && current && current.machine === machine && current.session === session
      && (!switching || sameTab(current.tab, tab)) && current.progress === progress
      && sameIdentity(current.identity, target.identity) && (current.stream || opening)) return;
    sessionLink = null;
    if (selected && !again && !reload && !roomTab && !switching) browser.remember(machine);
    if (!roomTab && !again && !reload && !switching) address.push(destination(machine, session));
    const full = (again || selected) && "full" in openEl.dataset;
    // Unchecking the default leaves the live stream on until it detaches.
    // An explicit tab switch can carry that grant, but cannot make it sticky.
    const keepTyping = switching && (typing || current.keepTyping);
    const declined = switching && recall(lastOpen, current.tab) === false;
    release();
    setFull(!!full);
    if (!again) {
      // A create receipt can precede our copy of the new session list.
      const ordinary = selected && active && !document.hidden && !roomTab && !pane && !photoSelection
        && !progress && (running(machine, session) || (fresh && m && !m.sessions.some(s => s.name === session)));
      if (ordinary && !switching && !reload && !fresh) tab ||= tabChoices.get(tabKey(target));
      // A switch carries the current choice. Otherwise an explicit choice for
      // this exact target wins over the default.
      const kept = recall(target, roomTab?.tab || tab);
      const chosen = switching ? choice : kept !== undefined ? (kept ? "manual" : "off")
        : choice === "default" && declinedIn(target) ? "off" : choice;
      if (switching && declined) remember(target, tab, false);
      lastOpen = { ...target, pane, roomTab, tab, selected: ordinary, choice: ordinary ? chosen : "off",
        remembered: switching && lastOpen?.remembered };
    }
    current = { ...target, pane, roomTab, tab: lastOpen.tab, progress: progress || roomTab?.readOnly === true, again, keepTyping, fresh,
      stream: null, photoSelection, photoEpoch: m?.photo_epoch };
    standaloneTools(!roomTab);
    (roomTab ? dock : view).append(openEl);
    emptyEl.hidden = !roomTab;
    openEl.hidden = false;
    nameEl.textContent = roomTab ? [roomTab.tab?.name, session, machine].filter(Boolean).join(" · ") : "";
    field("term-pane").textContent = pane ? "Select pane " + pane : "";
    typeBtn.hidden = current.progress;
    roomBtn.hidden = progress || !!roomTab;
    closeBtn.hidden = !!roomTab && !full;
    closeBtn.textContent = roomTab ? "Back to chat" : "Switch session";
    closeBtn.title = roomTab ? "Stop viewing. The session keeps running." : "Choose another session. This one keeps running.";
    more.open = false;
    ready = false;
    if (selected) openEl.focus({ preventScroll: true });
    fitViewport();
    startTerm(current);
    setTyping(false);
    refit();
    requestOpen();
    renderList();
  }

  function release() {
    clipboard.keep();
    cancelHiddenViewer();
    clearTimeout(streamTimer);
    clearTimeout(resizeTimer);
    tabs.dismiss();
    if (current?.stream) send("term_close", { stream: current.stream });
    badge.removeAttribute("aria-current");
    current = null;
    line.value = "";
    clipboard.update();
    photos.update();
    management.update();
    ready = false;
    if (typing || !keysEl.hidden) setTyping(false);
    drawType();
    interrupted();
    disposeTerm();
  }

  // xterm writes asynchronously. Never paint queued output into another stream.
  function disposeTerm() {
    dropHistory();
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
    sessionLink = null;
    if (forget) lastOpen = null;
    setFull(false);
    more.open = false;
    openEl.hidden = true;
    fitViewport();
    emptyEl.hidden = false;
    standaloneTools(false);
    view.append(openEl);
    renderList();
  }

  function reopen(room = false) {
    if (sessionLink) return resolveLink();
    if (!online || document.hidden || address.waiting || (current && (!current.paused || current.failure)) || !lastOpen) return;
    const { machine, session, pane, roomTab } = lastOpen;
    const m = hostFor(machine);
    if (!sameIdentity(lastOpen.identity, identity(m, session))) return;
    if (!roomTab && (!running(machine, session) || !sameRegistration(lastOpen, m))) return;
    if (current?.paused) {
      if (!active || !lastOpen.selected || current.waitingTabs || (current.tab && !listed(current))) return;
      current.paused = false;
      fitViewport();
      drawNote();
      requestOpen();
    } else if (roomTab ? room : active) open(machine, session, pane, roomTab, { again: true });
  }

  // ---------- frames from the server ----------
  // Keep the previous grants across a browser outage until a fresh list
  // distinguishes a reconnect from a different connector or session.
  let managed = [];
  function updateMachines(payload, welcome = false) {
    machines = payload?.machines || [];
    management.machinesChanged();
    // An empty welcome or an unreported connector can precede the first
    // live inventory. A reported disappearance or replacement is final.
    const awaiting = t => {
      const m = hostFor(t.machine);
      return (!current || current.paused) && ((welcome && !m) || (m && !m.reported && !m.error));
    };
    const changed = t => !sameIdentity(t.identity, identity(hostFor(t.machine), t.session));
    for (const old of managed.filter(t => !awaiting(t) && changed(t))) {
      const { machine, session } = old;
      retire(machine, session);
      shortcuts.forget(machine, session);
      if (stars.has(machine, session)) stars.toggle(machine, session);
      if (createOffer?.machine === machine && createOffer.session === session) clearNotice();
    }
    managed = managed.filter(awaiting).concat(machines.flatMap(m => m.sessions.filter(s => s.manage_id)
      .map(s => ({ machine: m.name, session: s.name, identity: identity(m, s.name) })).filter(t => t.identity)));
    // An empty welcome or an unreported computer proves nothing yet.
    // An incomplete tab report does not prove that a tab has gone.
    forget(({ target, tab }) => {
      const m = hostFor(target.machine);
      if ((welcome && !m) || (m && !m.reported && !m.error)) return false;
      if (!running(target.machine, target.session) || !sameRegistration(target, m)
        || !sameIdentity(target.identity, identity(m, target.session))) return true;
      if (!tab || waitingForTabs(m, target.session, tab.name)) return false;
      const scoped = m.sessions.find(s => s.name === target.session).room_tabs || [];
      return ![...terminalTabs(m, target.session).tabs, ...scoped].some(item => sameTab(item, tab));
    });
    if (lastOpen) {
      const { machine, session, roomTab } = lastOpen;
      const replaced = !roomTab && !sameRegistration(lastOpen, hostFor(machine));
      if (replaced || (!awaiting(lastOpen) && (changed(lastOpen) || (lastOpen.selected && !running(machine, session))))) {
        if (current) close();
        else lastOpen = null;
      } else if (lastOpen.tab && !awaiting(lastOpen) && !listed(lastOpen)) {
        // A fresh report can arrive before the corresponding close or reply.
        if (current && waitingForTabs(hostFor(machine), session, lastOpen.tab.name)) {
          pauseViewer(true);
        } else if (current) {
          if (current.stream) send("term_close", { stream: current.stream });
          endView("This tab is unavailable. Choose another in Tabs.");
        } else {
          tabChoices.delete(tabKey(lastOpen));
          lastOpen = null;
        }
      } else if (current?.waitingTabs && listed(current)) {
        current.waitingTabs = false;
      } else if (current?.tab && current.stream) {
        drawNote();
      }
    }
    if (!welcome) reopen();
    applyChoice();
    renderList();
  }

  function onFrame(f) {
    const p = f.payload || {};
    if (f.type.startsWith("pair_")) {
      pairing.frame(f.type, p);
      updateSetup();
    } else if (f.type.startsWith("term_photo_")) {
      photos.frame(f.type, p);
    } else if (f.type === "term_machines") {
      updateMachines(p);
    } else if (f.type === "term_tab_created" || f.type === "term_tab_create_failed") {
      tabs.result(f.type, p);
    } else if (f.type === "term_managed" || f.type === "term_manage_failed") {
      management.result(f.type, p);
    } else if (f.type === "term_created" || f.type === "term_create_failed") {
      // Only the answer to the request this page is waiting for counts.
      if (!creating || creating.request !== p.request || creating.machine !== p.machine) return;
      if (f.type === "term_created") created(p);
      else createFailed(p.message || "Could not create a terminal.", p.code === "unconfirmed");
    } else if (f.type === "term_opened") {
      if (typeof p.stream !== "string" || !p.stream || seenStreams.has(p.stream)) return;
      seenStreams.add(p.stream);
      if (!opening || opening.machine !== p.machine || opening.session !== p.session) {
        send("term_close", { stream: p.stream });
        return;
      }
      const wanted = current === opening && !!lastOpen;
      const tab = opening.roomTab?.tab || opening.tab;
      const matches = tab ? sameTab(tab, p.tab) && (!opening.tab || (lastOpen?.selected && listed(opening))) : !("tab" in p);
      clearTimeout(streamTimer);
      opening = null;
      if (wanted && !matches) {
        send("term_close", { stream: p.stream });
        return endView(current.roomTab ? "Could not verify the selected tab."
          : current.tab ? "Could not verify this tab. Choose another in Tabs."
          : "Unexpected terminal response. Choose the session again.");
      }
      if (!wanted) {
        send("term_close", { stream: p.stream });
        return requestOpen();
      }
      if (current.again && term.element.inert) {
        // Keep the old screen inert until we have a matching stream. Give
        // the new stream its own parser, modes, callbacks and input owner.
        disposeTerm();
        startTerm(current);
      }
      lastOpen.timedOut = false;
      current.stream = p.stream;
      guardScroll();
      current.received = false;
      waitForOutput();
      if (current.tab) {
        tabChoices.set(tabKey(current), current.tab);
        if (tabChoices.size > 256) tabChoices.delete(tabChoices.keys().next().value);
      }
      if (!current.roomTab) {
        badge.setAttribute("aria-current", "true");
        shortcuts.draw();
        drawNote();
      }
      if (current.again && lastOpen?.draft) {
        if (!current.progress && available(p.machine, p.session) && sameRegistration(lastOpen, hostFor(p.machine))) {
          line.value = lastOpen.draft;
          textForm.hidden = false;
        }
        delete lastOpen.draft;
      }
      clipboard.update();
      ready = !current.progress && !lastOpen.waitForOutput && (!lastOpen.selected || eligible(true));
      applyChoice();
      drawKeys();
      drawMore();
      drawSend();
      refit();
    } else if (f.type === "term_output") {
      if (term && current?.stream && current.stream === p.stream && p.data) {
        const owner = current;
        let bytes;
        try { bytes = b64ToBytes(p.data); } catch { return; }
        if (!bytes.length) return;
        if (owner.received && !historyView) return term.write(bytes);
        term.write(bytes, () => {
          if (owner !== current || owner.stream !== p.stream) return;
          historyView?.capture();
          if (owner.received) return;
          owner.received = true;
          clearTimeout(streamTimer);
          interrupted();
          if (lastOpen.waitForOutput) {
            lastOpen.waitForOutput = false;
            ready = !owner.progress && (!lastOpen.selected || eligible(true));
            applyChoice();
          }
        });
      }
    } else if (f.type === "term_closed") {
      if (!p.stream) return;
      seenStreams.add(p.stream);
      if (current?.stream === p.stream) {
        // The relay retires the stream before broadcasting the new list.
        if (current.tab && lastOpen?.selected && p.reason === "Tab unavailable") {
          current.stream = null;
          return pauseViewer(true);
        }
        if (!current.received && p.reason === "could not attach") {
          return openFailed("Could not attach to the terminal.");
        }
        endView(current.roomTab ? p.reason || "Terminal unavailable." : `Closed (${p.reason || "ended"})`);
      }
    } else if (f.type === "term_error") {
      if (!opening) return;
      const wanted = opening === current;
      clearTimeout(streamTimer);
      opening = null;
      if (!wanted) return requestOpen();
      openFailed(p.message || (current.roomTab ? "Could not open the selected tab." : "Could not open that session."));
    }
  }

  // ---------- controls ----------
  typeBtn.addEventListener("click", () => {
    const paused = !typing && wanted();
    if (!paused && !typing && lastOpen?.selected && !eligible(true)) return;
    const before = typing;
    if (paused) current.keepTyping = false;
    else setTyping(!typing);
    // Nothing changed: the grant could not be sent.
    if (!paused && typing === before) return;
    if (lastOpen) {
      lastOpen.choice = typing ? "manual" : "off";
      keepChoice(typing);
    }
    drawType();
    drawNote();
  });
  roomBtn.addEventListener("click", () => {
    if (!current || current.roomTab || current.progress || !online) return;
    setFull(false);
    onRoom(current.machine, current.session, current.tab);
  });
  joinBtn.addEventListener("click", () => {
    if (!current || current.progress || current.pane || !online || joinBtn.hidden) return;
    setFull(false);
    onChat(current.machine, current.session, current.roomTab, current.tab);
  });
  closeBtn.addEventListener("click", () => {
    if (current?.roomTab) return field("return-room").click();
    address.push({ view: "terminals" });
    search.value = "";
    starredOnly.setAttribute("aria-pressed", "false");
    close();
    emptyEl.scrollTop = 0;
    (desktop.matches && !search.hidden ? search : field("sessions-title")).focus({ preventScroll: true });
  });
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

  // Keep a standalone viewer in place during a passive interruption. Keep
  // only the unsent line in its original field. Never buffer keystrokes.
  function pauseViewer(waitingTabs = false) {
    if (management.confirming()) return detachForChange();
    clipboard.keep();
    cancelHiddenViewer();
    clearTimeout(streamTimer);
    if (typing) lastOpen.refocus = desktop.matches && screenEl.contains(document.activeElement);
    const stream = current.stream;
    // Invalidate callbacks and any open still waiting for a reply.
    current = { ...current, stream: null, paused: true, again: true, keepTyping: false,
      waitingTabs: waitingTabs || current.waitingTabs };
    dropHistory();
    if (stream) send("term_close", { stream });
    tabs.dismiss();
    more.open = false;
    badge.removeAttribute("aria-current");
    ready = false;
    setTyping(false);
    term.element.inert = true;
    if (current.failure) {
      noteEl.textContent = current.failure;
      interrupted(current.failure, true);
    } else interrupted(current.waitingTabs ? "Waiting for this tab to be verified. Typing paused."
      : "Reconnecting… Typing paused. Check the terminal before retyping.");
    shortcuts.draw();
    drawMore();
  }

  function cancelHiddenViewer() {
    clearTimeout(hiddenViewer?.timer);
    hiddenViewer = null;
  }

  // Detaching a whole session makes the connector rediscover native focus.
  // Keep the working client and parser across a tab switch. A hidden phone
  // constrains other viewers' terminal size, so release it much sooner.
  function holdViewer() {
    if (hiddenViewer) return;
    const delay = desktop.matches ? 15 * 60 * 1000 : 5000;
    const hold = hiddenViewer = { until: Date.now() + delay };
    hold.timer = setTimeout(() => {
      if (hiddenViewer === hold && document.hidden) pauseViewer();
    }, delay);
    lastOpen.refocus = typing && desktop.matches && screenEl.contains(document.activeElement);
    ready = false;
    setTyping(false);
    term.blur();
    line.blur();
    term.element.inert = true;
    tabs.dismiss();
    more.open = false;
    guardScroll();
  }

  function suspend() {
    if (!current) return;
    if (management.confirming()) detachForChange();
    else if (lastOpen?.selected) {
      if (current.stream && current.received && progressKnown && lastOpen.remembered) holdViewer();
      else pauseViewer();
    } else {
      // A link may background the page. Keep only unsent plain text, in
      // memory, with the exact target that reopen() will check on return.
      if (lastOpen && line.value && !current.progress) lastOpen.draft = line.value;
      close(false);
    }
  }
  document.addEventListener("focusin", () => {
    if (lastOpen) lastOpen.refocus = false;
  });
  // Leaving the document, including a return through the back-forward cache,
  // must have the same passive link behavior as a fresh load.
  window.addEventListener("pagehide", () => {
    saveReload();
    if (active) close();
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) suspend();
    else {
      if (hiddenViewer) {
        // Background timers can be frozen until the document is visible.
        if (Date.now() >= hiddenViewer.until) pauseViewer();
        else {
          cancelHiddenViewer();
          term.element.inert = false;
          applyChoice();
        }
      }
      fitViewport();
      reopen();
      if (current) drawMore();
    }
  });

  return {
    // Will opening this room terminal turn typing on again?
    typesAgain: (machine, session, tab) => recall(sessionTarget(hostFor(machine), machine, session), tab) === true,
    open, restoreReload, available, changing: management.changing,
    locate(t) {
      search.value = "";
      starredOnly.setAttribute("aria-pressed", String(t.filter === "starred"));
      // Cancel a pending open or restoration on every navigation.
      close();
      if (t.session && !t.bad) {
        sessionLink = { route: t, hash: location.hash };
        resolveLink();
      }
      emptyEl.scrollTop = 0;
    },
    close,
    reopen,
    setup: openSetup,
    checkProgress() {
      progressKnown = true;
      resolveLink();
      if (lastOpen?.selected && isProgress(lastOpen.machine, lastOpen.session)) {
        if (hiddenViewer && !lastOpen.tab) return close();
        lastOpen.selected = false;
        lastOpen.choice = "off";
        delete lastOpen.draft;
        if (lastOpen.tab) {
          tabChoices.delete(tabKey(lastOpen));
          if (current?.stream) send("term_close", { stream: current.stream });
          if (current) endView("This session is now agent progress.");
          else lastOpen = null;
        }
      }
      forget(({ target }) => isProgress(target.machine, target.session));
      if (current && !current.progress && isProgress(current.machine, current.session)) {
        current.progress = true;
        line.value = "";
        ready = false;
        typeBtn.hidden = roomBtn.hidden = true;
        setTyping(false);
      }
      applyChoice();
      shortcuts.draw();
      renderPicker();
      drawMore();
    },
    // Is the chosen session connected, or on its way?
    live: () => !!current && (!!current.stream || opening === current),
    machine: () => current?.machine || "",
    onFrame,
    pairing,
    setMachines(payload) {
      online = true;
      updateMachines(payload, true);
    },
    show() {
      active = true;
      view.hidden = false;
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
      tabs.interrupted();
      pairing.reset();
      progressKnown = false;
      opening = null;
      machines = [];
      if (current) current.stream = null;
      suspend();
      management.reset();
      if (creating) lostCreate();
      renderList();
    },
  };
}
