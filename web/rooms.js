import { createPrompts } from "./prompts.js?v=31";

const el = id => document.getElementById(id);
function node(tag, text, cls) {
  const item = document.createElement(tag);
  if (text != null) item.textContent = text;
  if (cls) item.className = cls;
  return item;
}
function button(text, click, cls) {
  const b = node("button", text, cls);
  b.type = "button";
  b.onclick = click;
  return b;
}
function options(select, pairs, value) {
  select.replaceChildren(...pairs.map(([id, label]) => new Option(label, id)));
  if (pairs.some(([id]) => id === value)) select.value = value;
}
function uuid() {
  // Private HTTP origins may not expose randomUUID.
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  return Array.from(bytes, (v, i) =>
    ([4, 6, 8, 10].includes(i) ? "-" : "") + v.toString(16).padStart(2, "0")).join("");
}

export function directed(agents, selected, raw) {
  const input = raw.trim();
  const mention = /^@(\S*)/.exec(input);
  const agent = agents.find(a => mention
    ? a.name.toLowerCase() === mention[1].toLowerCase()
    : a.id === selected);
  const text = input.slice(mention?.[0].length || 0).trim();
  if (!agent) return { error: mention ? "Unknown agent. Check the name after @." : "Select an agent." };
  if (!text) return { error: "Write a message." };
  return { agent, text };
}

// The partial @name being typed at the caret, or null. Only an @ at the start
// of a word counts, and never one inside a code fence or inline code.
export function mentionQuery(text, caret) {
  const before = text.slice(0, caret);
  if ((before.match(/```/g) || []).length % 2) return null;
  const line = before.replace(/```[\s\S]*?```/g, "").split("\n").at(-1);
  if ((line.match(/`/g) || []).length % 2) return null;
  const m = /(?:^|\s)@([\w-]*)$/.exec(before);
  return m ? m[1] : null;
}

// Replace the @word at the caret with "@name " and return the new caret.
export function applyMention(text, caret, name) {
  const before = text.slice(0, caret).replace(/@[\w-]*$/, "@" + name + " ");
  const after = text.slice(caret).replace(/^[\w-]*\s?/, "");
  return { text: before + after, caret: before.length };
}

// A free name for a copy of an agent: name-copy, then name-copy-2 and so on,
// cut to the 32 character limit. Names compare without case, like the server.
export function copyName(name, taken) {
  const used = new Set(taken.map(n => n.toLowerCase()));
  const base = name.replace(/[^A-Za-z0-9_-]/g, "") || "agent";
  for (let n = 1; ; n++) {
    const suffix = n === 1 ? "-copy" : "-copy-" + n;
    const next = base.slice(0, 32 - suffix.length) + suffix;
    if (!used.has(next.toLowerCase())) return next;
  }
}

// Distinct models already used with a provider, in any room.
export function modelsFor(rooms, provider) {
  const models = rooms.flatMap(r => r.agents)
    .filter(a => a.provider === provider && a.model?.trim()).map(a => a.model.trim());
  return [...new Set(models)].sort();
}

// Original geometric portraits. Only the local palette and geometry enter the SVG.
function portrait(agent, roster) {
  const badge = node("span", null, "portrait");
  badge.setAttribute("aria-hidden", "true");
  if (!agent) {
    badge.textContent = "You";
    badge.classList.add("self");
    return badge;
  }
  let seed = 17;
  for (const c of agent.name) seed = (seed * 31 + c.codePointAt(0)) >>> 0;
  const colors = ["#6955c3", "#187868", "#aa5426", "#346abd", "#aa4276", "#407884"];
  // Agents are appended in creation order, so an existing identity stays stable.
  const slot = roster.indexOf(agent);
  const color = colors[slot % colors.length];
  const shape = ["M9 12L7 5L15 10H25L33 5L31 12", "M20 12V5M16 5H24", "M13 12L10 6M27 12L30 6"][(seed + slot) % 3];
  const eyes = ["M14 19v3m12-3v3", "M12 21l3-2 2 2m6 0 2-2 3 2", "M13 20h3m9 0h2"][Math.floor(seed / 7) % 3];
  badge.innerHTML = `<svg viewBox="0 0 40 40" fill="none" stroke-linecap="round" stroke-linejoin="round">
    <rect width="40" height="40" rx="13" fill="${color}"/>
    <path d="${shape}" stroke="white" stroke-width="2.5"/>
    <rect x="5" y="10" width="30" height="22" rx="${5 + seed % 7}" fill="#fafafa"/>
    <rect x="8" y="14" width="24" height="13" rx="6" fill="#1d2434"/>
    <path d="${eyes}" stroke="#9afbe3" stroke-width="2.5"/>
    <path d="M18 29h4" stroke="${color}" stroke-width="1.6"/>
  </svg>`;
  return badge;
}

function prose(text) {
  const block = node("div", null, "prose");
  for (const piece of text.split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/g)) {
    if (/^`[^`\n]+`$/.test(piece)) block.append(node("code", piece.slice(1, -1)));
    else if (/^\*\*[^*\n]+\*\*$/.test(piece)) block.append(node("strong", piece.slice(2, -2)));
    else block.append(piece);
  }
  return block;
}

function message(m, agents) {
  const item = node("article", null, "turn");
  if (m.id) item.dataset.message = m.id;
  const by = node("div", null, "byline");
  const time = node("time", new Date(m.at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }));
  time.dateTime = m.at;
  time.title = new Date(m.at).toLocaleString();
  const agent = agents.find(a => a.id === m.agent_id);
  const self = m.author === "You";
  const label = self && agent ? "You → @" + agent.name
    : self && m.agent_id ? "You → removed agent"
    : !self && !agent ? m.author + " (removed)" : m.author;
  by.append(node("strong", label), time);
  item.append(self || agent ? portrait(self ? null : agent, agents) : node("span", "?", "portrait"), by);
  const parts = m.text.split("```");
  parts.forEach((part, i) => {
    if (i % 2) {
      const pre = node("pre");
      pre.append(node("code", part.replace(/^[\w+.-]*\r?\n/, "")));
      item.append(pre);
    } else if (part.trim()) item.append(prose(part.trim()));
  });
  return item;
}

export function createRooms(send, navigate, openLive, terms) {
  const draft = el("draft"), history = el("history");
  const sendTo = el("send-to"), list = el("mention-list"), chips = el("recipient-chips");
  const modal = el("room-modal"), form = el("room-form"), fields = form.elements;
  const prompts = createPrompts(el("git-input"), send, openLive);
  let rooms = [], machines = [], selected, view, operation, pending, failure, notice = "";
  let connected = false, ready = false, historyKey, timer;
  const room = () => rooms.find(r => r.id === selected);
  const available = () => machines.filter(m => m.projects?.length && m.providers?.length && !m.error);
  const online = () => connected && ready;
  const locked = () => !online() || !!pending;

  // Keep unsent text out of persistent shared storage. Never replay on reconnect.
  const drafts = new Map(), answers = new Map();
  const saved = () => drafts.get(selected) || {};
  function remember(to) {
    if (selected) drafts.set(selected, { text: draft.value, to });
  }
  function save() {
    remember(saved().to);
  }
  // A draft written for a removed agent never moves to another one, even one
  // that reuses the name. The user must pick a recipient again.
  function orphaned() {
    const to = saved().to;
    return !!to && !!draft.value.trim() && !room()?.agents.some(a => a.id === to);
  }
  // The agent last addressed in this room, else the first agent.
  function recipient() {
    const agents = room()?.agents || [];
    return agents.find(a => a.id === saved().to) || (orphaned() ? null : agents[0]) || null;
  }
  function select(id, to) {
    save();
    closeMenu();
    selected = id;
    try { sessionStorage.setItem("tether-room", id); } catch {}
    draft.value = drafts.get(id)?.text || "";
    if (to && !draft.value) drafts.set(id, { text: "", to });
    el("toggle-agents").setAttribute("aria-expanded", "false");
    navigate("rooms");
    render();
  }

  // Unread counts are kept per browser: room id to the id of the last message
  // seen. Ids only, never text. Without localStorage they live in memory.
  const READ = "tether-last-read";
  let lastRead = {};
  function stored() {
    try { return JSON.parse(localStorage.getItem(READ)) || {}; } catch { return {}; }
  }
  // Two tabs share storage, so keep whichever id is later in the room. An id
  // the room no longer has (trimmed history) counts as the earlier one.
  function later(r, a, b) {
    const at = id => r.messages.findIndex(m => m.id === id);
    return at(b) > at(a) ? b : a;
  }
  // A room seen for the first time counts as read, so a new browser does not
  // show every old message as unread. Pruning drops rooms that are gone.
  function merged(prune) {
    const saved = stored(), next = prune ? {} : { ...saved, ...lastRead };
    for (const r of rooms) {
      const ids = [saved[r.id], lastRead[r.id]].filter(id => id !== undefined);
      next[r.id] = ids.length ? ids.reduce((a, b) => later(r, a, b)) : r.messages.at(-1)?.id || "";
    }
    return next;
  }
  function keep(prune) {
    lastRead = merged(prune);
    const text = JSON.stringify(lastRead);
    try { if (localStorage.getItem(READ) !== text) localStorage.setItem(READ, text); } catch {}
  }
  // The open room is read while the Rooms view is on screen.
  const reading = r => !!r && r === room() && view === "rooms" && !document.hidden
    && (dock.hidden || !narrow.matches);
  function markRead(r) {
    if (!reading(r)) return;
    const id = r.messages.at(-1)?.id || "";
    if (lastRead[r.id] !== id) {
      lastRead[r.id] = id;
      keep(false);
    }
  }
  function unread(r) {
    if (reading(r)) return 0;
    const from = r.messages.findIndex(m => m.id === lastRead[r.id]);
    return r.messages.slice(from + 1).filter(m => m.author !== "You").length;
  }
  const capped = n => n > 99 ? "99+" : String(n);
  // Newest activity first. Rooms without messages follow, newest created first
  // (the server lists rooms in creation order). Only room data sets the order.
  function ordered() {
    const at = r => r.messages.at(-1)?.at || "";
    return rooms.map((r, i) => [r, i])
      .sort(([a, i], [b, j]) => at(a) === at(b) ? j - i : at(a) < at(b) ? 1 : -1)
      .map(([r]) => r);
  }
  addEventListener("storage", e => {
    if (e.key !== READ && e.key !== null) return;
    lastRead = merged(false);
    render();
  });
  document.addEventListener("visibilitychange", () => render());

  let removal;
  function mustStop(a) {
    return ["working", "waiting", "question", "unconfirmed"].includes(a.state);
  }
  function feedback() {
    const box = el("room-feedback");
    box.replaceChildren();
    const status = !connected ? "Offline. Reconnecting…" : !ready ? "Loading rooms…" : "";
    if (status) box.append(node("span", status));
    if (pending) {
      box.append(node("span", pending.uncertain ? "Delivery unconfirmed. Check the room before retrying." : "Waiting for confirmation…"));
      if (pending.uncertain && online()) {
        box.append(button("Retry", transmit), button("Dismiss", () => finish()));
      }
    } else if (failure) {
      box.append(node("span", failure), button("Dismiss", () => finish()));
    }
    box.hidden = !box.childElementCount;
    const target = removal && room()?.agents.find(a => a.id === removal.id);
    const deleting = operation === "room_delete";
    if (modal.open && ((removal && !target) || (deleting && room()?.title !== removalTitle))) modal.close();
    const stale = stalePin();
    const blocked = deleting ? room()?.agents.some(mustStop) : target && mustStop(target);
    const warning = blocked ? "Stop active agents first, including any awaiting input or confirmation." : "";
    el("room-submit").disabled = locked() || !!blocked || !!stale || (withAgent() && !available().length);
    el("form-error").textContent = modal.open ? status || (pending ? "Waiting for confirmation…"
      : stale || failure || warning || (operation !== "room_create" || (withAgent() && available().length) ? notice : "")) : "";
  }
  function finish(error) {
    clearTimeout(timer);
    pending = null;
    failure = error;
    render();
  }
  function uncertain() {
    if (!pending) return;
    pending.uncertain = true;
    if (modal.open) modal.close();
    render();
  }
  function transmit() {
    clearTimeout(timer);
    pending.uncertain = false;
    if (!send(pending.type, pending.payload)) return uncertain();
    timer = setTimeout(uncertain, 15000);
    render();
  }
  function request(type, data) {
    if (locked()) return;
    failure = "";
    pending = { type, payload: { ...data, request_id: uuid() }, raw: draft.value };
    transmit();
  }
  function response(type, p) {
    if (!pending || p.request_id !== pending.payload.request_id) return;
    // A timed-out turn is recorded in the room. Its warning follows the
    // agent state so a late result can clear it without a manual dismissal.
    if (type === "room_error" && p.code !== "run_unconfirmed") {
      return finish(p.message || "Request failed. Try again.");
    }
    const { type: action, payload, raw } = pending;
    if (action === "room_answer") answers.delete(payload.question_id);
    if (action === "room_send") {
      const saved = drafts.get(payload.room_id);
      if (saved?.text === raw) saved.text = "";
      if (selected === payload.room_id && draft.value === raw) draft.value = "";
    }
    modal.close();
    finish();
    if (action === "room_create" || action === "room_agent_add") select(p.room_id, p.agent_id);
  }

  function choices() {
    const machine = available().find(m => m.name === fields.machine.value);
    for (const key of ["project", "provider"]) {
      const input = fields[key];
      options(input, (machine?.[key + "s"] || []).map(v => [v, v]), input.value);
    }
    suggest();
    pins();
  }
  // Create room can include its first agent. Add agent always has one.
  function withAgent() {
    return operation === "room_agent_add" || (operation === "room_create" && fields.start.value === "agent");
  }
  // Sessions to pin on the selected machine. A choice never moves to another
  // machine. One that ends stays listed as ended, so losing it is visible.
  let pinnedOn = "";
  function pins() {
    const machine = fields.machine.value;
    const live = machine ? terminals({ machine }).map(s => [s.name, s.name]) : [];
    const chosen = pinnedOn === machine ? fields.terminal.value : "";
    pinnedOn = machine;
    if (chosen && !live.some(([name]) => name === chosen)) live.push([chosen, chosen + " (ended)"]);
    options(fields.terminal, [["", live.length ? "No terminal" : machine ? "No live sessions on " + machine : "Choose a machine first"], ...live], chosen);
    fields.terminal.disabled = operation !== "room_create" || !live.length;
  }
  function stalePin() {
    const name = fields.terminal.value;
    if (operation !== "room_create" || !withAgent() || !name || terminals({ machine: fields.machine.value }).some(s => s.name === name)) return "";
    return "Session " + name + " has ended. Choose another or No terminal.";
  }
  // Show the parts of the form that match the action and starting point.
  function layout() {
    const creating = operation === "room_create", missing = creating && withAgent() && !available().length;
    el("start-field").hidden = el("start-field").disabled = !creating;
    el("agent-fields").hidden = el("agent-fields").disabled = !withAgent() || missing;
    el("pin-field").hidden = !creating;
    el("no-machine").hidden = !missing;
    el("no-machine-title").textContent = machines.length ? "No connected machine is ready for agents." : "No machines connected.";
    modal.toggleAttribute("data-wide", creating);
  }
  // Models used before with the selected provider. Free text still works.
  function suggest() {
    el("model-list").replaceChildren(...modelsFor(rooms, fields.provider.value).map(m => new Option(m)));
  }
  function permissionNote() {
    el("permission-note").textContent = "This agent can edit files in the project.";
    el("permission-note").hidden = fields.permission.value !== "workspace-write";
  }
  // Write access chosen for one project never carries over to another.
  function readOnly() {
    if (operation !== "room_create" || fields.permission.value === "read-only") return;
    fields.permission.value = "read-only";
    el("permission-note").textContent = "Permission is back to Read only because the machine or project changed.";
    el("permission-note").hidden = false;
  }
  // Fill the add form from an agent. A machine, project or provider that is
  // not available now stays unselected, and the message line names it.
  function copyFrom(source) {
    const missing = [];
    for (const key of ["machine", "project", "provider"]) {
      const input = fields[key];
      if ([...input.options].some(o => o.value === source[key])) {
        input.value = source[key];
        if (key === "machine") choices();
      } else {
        input.selectedIndex = -1;
        if (key === "machine") {
          choices();
          for (const other of [fields.project, fields.provider]) other.selectedIndex = -1;
          missing.push("Machine " + source.machine);
          break;
        }
        missing.push(key[0].toUpperCase() + key.slice(1) + " " + source[key]);
      }
    }
    suggest();
    fields.name.value = copyName(source.name, room().agents.map(a => a.name));
    fields.model.value = source.model || "";
    fields.permission.value = source.permission === "workspace-write" ? "workspace-write" : "read-only";
    notice = missing.length ? missing.join(", ") + (missing.length > 1 ? " are" : " is") + " not available. Choose one to continue." : "";
  }
  function loadMachines() {
    const before = fields.machine.value;
    options(fields.machine, available().map(m => [m.name, m.name + ({ local: " · local", ssh: " · SSH" }[m.transport] || "")]), before);
    if (before && before !== fields.machine.value) fields.machine.selectedIndex = -1;
    choices();
  }
  // A notice about a missing or changed choice goes once all three are set.
  function settle() {
    if (!notice || ![fields.machine, fields.project, fields.provider].every(input => input.value)) return;
    notice = "";
    feedback();
  }
  fields.machine.onchange = () => {
    choices();
    readOnly();
    settle();
  };
  fields.project.onchange = () => {
    readOnly();
    settle();
  };
  fields.terminal.onchange = pins;
  // A refused setup stays open to fix. Its message goes with the next change.
  form.onchange = () => {
    if (operation !== "room_create") return;
    if (!pending) failure = "";
    layout();
    feedback();
  };
  fields.provider.onchange = () => {
    suggest();
    settle();
  };
  fields.permission.onchange = permissionNote;
  let removalTitle;
  function edit(type, agent, source) {
    if (locked()) return;
    if (type === "room_agent_add" && !source && !available().length) return navigate("machines");
    operation = type;
    failure = notice = "";
    form.reset();
    const adding = type === "room_agent_add";
    removal = agent;
    removalTitle = room()?.title;
    const destructive = !!agent || type === "room_delete";
    const label = agent ? "Remove agent" : destructive ? "Delete room" : adding ? "Add agent" : type === "room_create" ? "Create room" : "Rename room";
    el("modal-heading").textContent = destructive
      ? (agent ? "Remove @" + agent.name + " from “" : "Delete “") + removalTitle + "”?"
      : source ? "Duplicate @" + source.name : label;
    const note = el("room-consequences");
    note.hidden = !destructive;
    note.textContent = agent
      ? "Messages keep their original author. The agent name can be reused. Processes, files and terminals stay untouched."
      : "This permanently deletes the room, its agents and all its messages from Tether. Processes, files and terminals stay untouched.";
    el("room-submit").className = destructive ? "danger" : "primary";
    el("room-submit").textContent = label;
    el("title-field").hidden = fields.title.disabled = adding || destructive;
    layout();
    if (type === "room_rename") fields.title.value = room().title;
    if (adding || type === "room_create") {
      fields.machine.replaceChildren();
      fields.terminal.replaceChildren();
      loadMachines();
      if (source) copyFrom(source);
      permissionNote();
    }
    modal.showModal();
    feedback();
    (destructive ? el("room-cancel") : adding ? fields.name : fields.title).focus();
  }
  form.onsubmit = event => {
    event.preventDefault();
    if (!modal.open || el("room-submit").disabled) return;
    if (operation === "room_delete") return request(operation, { room_id: selected });
    if (removal) return request(operation, { room_id: selected, agent_id: removal.id });
    const data = Object.fromEntries(new FormData(form));
    if (operation !== "room_create") data.room_id = selected;
    if (operation === "room_agent_add") {
      if (room().agents.some(a => a.name.toLowerCase() === data.name.toLowerCase())) {
        el("form-error").textContent = "Choose a unique agent name.";
        return;
      }
      data.model = data.model.trim();
    } else {
      data.title = data.title.trim();
      if (!data.title) {
        el("form-error").textContent = "Enter a room title.";
        return;
      }
    }
    if (operation === "room_create") {
      const { title, start, ...agent } = data;
      return request(operation, start === "agent" ? { title, agent: { ...agent, model: agent.model.trim() } } : { title });
    }
    request(operation, data);
  };
  el("room-cancel").onclick = () => modal.close();
  el("setup-machine").onclick = () => {
    modal.close();
    navigate("machines");
  };
  el("new-room").onclick = () => edit("room_create");
  el("delete-room").onclick = () => edit("room_delete");
  el("rename-room").onclick = () => edit("room_rename");
  el("add-agent").onclick = () => edit("room_agent_add");
  el("toggle-agents").onclick = e => {
    const b = e.currentTarget;
    b.setAttribute("aria-expanded", String(b.getAttribute("aria-expanded") !== "true"));
  };
  el("input-shortcut").onclick = () => navigate("input");
  function setup(method) {
    navigate("machines");
    el("setup").hidden = false;
    el("method").value = method;
    el("method").dispatchEvent(new Event("input", { bubbles: true }));
    el("machine").focus();
  }
  el("connect-from-rooms").onclick = () => setup("direct");
  el("connect-machine").onclick = () => setup("direct");
  el("connect-ssh").onclick = () => setup("ssh");
  el("cancel-setup").onclick = () => {
    el("setup").hidden = true;
    el("connect-from-rooms").focus();
  };

  function status(a) {
    if (online() && a.state === "unconfirmed") return a.state;
    if (!online() || !machines.some(m => m.name === a.machine && m.projects?.includes(a.project) && m.providers?.includes(a.provider))) return "offline";
    return a.state === "offline" ? "error" : a.state;
  }
  function stateLabel(state) {
    if (state === "idle") return "Ready";
    if (state === "working" || state === "waiting") return "Working";
    if (state === "question") return "Needs input";
    return "Unavailable";
  }
  function unavailableReason(a, state) {
    if (state === "offline") {
      if (!online()) return "Offline. Reconnecting…";
      const machine = machines.find(m => m.name === a.machine);
      if (!machine) return "Machine offline.";
      if (!machine.projects?.includes(a.project)) return "Project unavailable.";
      return "Provider unavailable.";
    }
    if (a.state === "offline") return "Agent went offline. Send a message to retry.";
    if (state === "stopped") return "Stopped. Select Start to resume.";
    if (state === "unconfirmed") return "Delivery unconfirmed.";
    if (state === "error") return "Run failed. Send a message to retry.";
    return "Unknown agent state.";
  }
  function pickable(a) {
    return ["idle", "error", "question"].includes(status(a));
  }
  function compose() {
    grow();
    const agents = room()?.agents || [];
    const orphan = orphaned();
    const result = orphan ? {} : directed(agents, recipient()?.id, draft.value);
    const { agent, error } = result;
    if (agent && draft.value.trim().startsWith("@") && agent.id !== saved().to) remember(agent.id);
    const to = orphan ? null : recipient();
    sendTo.textContent = to ? "To @" + to.name : "Choose recipient";
    sendTo.title = to ? "Change recipient" : "Choose who gets this draft";
    for (const chip of chips.children) chip.setAttribute("aria-pressed", String(chip.dataset.agent === to?.id));
    if (orphan) {
      el("room-send").disabled = true;
      el("draft-note").textContent = "Recipient removed. Choose an agent to send this draft.";
      return;
    }
    const blocked = agent && !pickable(agent);
    el("room-send").disabled = locked() || !!error || blocked;
    el("draft-note").textContent = !online() ? "Offline. Draft kept in this tab."
      : agent?.state === "unconfirmed" ? agent.error
      : blocked ? "@" + agent.name + " is " + status(agent) + "."
      : draft.value.trim() && !mentionStart() ? error || "" : "";
    return agent;
  }
  // Address an agent explicitly, replacing any leading @name in the draft.
  function address(id) {
    draft.value = draft.value.replace(/^\s*@[\w-]+\s*/, "");
    remember(id);
    compose();
    draft.focus();
  }

  // One list serves both the @ completion and the "To @name" label.
  let menu = null, dismissed = null;
  function mentionStart() {
    const q = mentionQuery(draft.value, draft.selectionStart);
    return q === null || draft.selectionStart !== draft.selectionEnd ? null
      : { q, at: draft.selectionStart - q.length - 1 };
  }
  function openMenu(mode) {
    const agents = room()?.agents || [];
    let items = agents;
    if (mode === "mention") {
      const found = mentionStart();
      if (!found) dismissed = null;
      if (!found || found.at === dismissed) return closeMenu();
      items = agents.filter(a => a.name.toLowerCase().startsWith(found.q.toLowerCase()));
    }
    if (!items.length) return closeMenu();
    const previous = menu?.items[menu.index]?.id;
    let index = items.findIndex(a => a.id === previous && pickable(a));
    if (index < 0) index = items.findIndex(pickable);
    menu = { mode, items, index };
    drawMenu();
  }
  function closeMenu() {
    menu = null;
    drawMenu();
  }
  function drawMenu() {
    list.hidden = !menu;
    draft.setAttribute("aria-expanded", String(!!menu));
    sendTo.setAttribute("aria-expanded", String(menu?.mode === "address"));
    draft.removeAttribute("aria-activedescendant");
    if (!menu) return list.replaceChildren();
    list.replaceChildren(...menu.items.map((a, i) => {
      const state = status(a);
      const row = node("div", null, "mention");
      row.id = "mention-" + a.id;
      row.setAttribute("role", "option");
      row.setAttribute("aria-selected", String(i === menu.index));
      if (!pickable(a)) row.setAttribute("aria-disabled", "true");
      row.append(node("strong", "@" + a.name), node("span", stateLabel(state), "state " + state));
      // Act before the textarea can lose focus, which keeps a phone keyboard open.
      row.onpointerdown = e => {
        e.preventDefault();
        choose(i);
      };
      return row;
    }));
    const active = list.children[menu.index];
    if (active) draft.setAttribute("aria-activedescendant", active.id);
  }
  function move(step) {
    const n = menu.items.length;
    let i = menu.index;
    for (let k = 0; k < n; k++) {
      i = (i + step + n) % n;
      if (pickable(menu.items[i])) {
        menu.index = i;
        break;
      }
    }
    drawMenu();
    list.children[menu.index]?.scrollIntoView({ block: "nearest" });
  }
  function choose(i) {
    const a = menu?.items[i];
    if (!a || !pickable(a)) return;
    const mode = menu.mode;
    closeMenu();
    if (mode === "address") return address(a.id);
    const next = applyMention(draft.value, draft.selectionStart, a.name);
    draft.value = next.text;
    draft.focus();
    draft.setSelectionRange(next.caret, next.caret);
    // Only a leading @name chooses the recipient.
    if (draft.value.trimStart().toLowerCase().startsWith("@" + a.name.toLowerCase() + " ")) remember(a.id);
    else save();
    compose();
  }
  list.onmousedown = e => e.preventDefault();
  sendTo.onmousedown = e => { if (menu) e.preventDefault(); };
  sendTo.onclick = () => {
    if (menu?.mode === "address") return closeMenu();
    openMenu("address");
    draft.focus();
  };
  draft.oninput = () => {
    compose();
    save();
    openMenu("mention");
  };
  draft.onclick = () => openMenu("mention");
  draft.onkeyup = e => {
    if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) openMenu("mention");
  };
  draft.onblur = () => closeMenu();
  draft.onkeydown = e => {
    if (e.isComposing || e.keyCode === 229) return;
    if (menu) {
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        return move(e.key === "ArrowDown" ? 1 : -1);
      }
      if (e.key === "Escape") {
        e.preventDefault();
        if (menu.mode === "mention") dismissed = mentionStart()?.at ?? null;
        return closeMenu();
      }
      if ((e.key === "Enter" || e.key === "Tab") && !e.shiftKey && menu.index >= 0) {
        e.preventDefault();
        return choose(menu.index);
      }
      if (e.key === "Tab") closeMenu();
    }
    if (e.key === "Enter" && !e.shiftKey && !matchMedia("(pointer: coarse)").matches) {
      e.preventDefault();
      el("room-compose").requestSubmit();
    }
  };
  el("room-compose").onsubmit = e => {
    e.preventDefault();
    const agent = compose();
    if (el("room-send").disabled) return;
    const { text } = directed(room().agents, agent.id, draft.value);
    remember(agent.id);
    request("room_send", { room_id: selected, agent_id: agent.id, text });
  };
  function drawChips(r) {
    chips.hidden = r.agents.length < 2;
    chips.replaceChildren(...r.agents.map(a => {
      const state = status(a);
      const chip = button("@" + a.name, () => address(a.id), "chip");
      chip.dataset.agent = a.id;
      if (!pickable(a)) {
        chip.classList.add("busy");
        chip.append(node("small", stateLabel(state)));
      }
      return chip;
    }));
  }

  function agentCard(a) {
    const card = node("article", null, "agent-card");
    const head = node("div", null, "room-row");
    const state = status(a);
    const identity = node("div", null, "identity");
    const name = button("@" + a.name, () => {
      el("toggle-agents").setAttribute("aria-expanded", "false");
      address(a.id);
    }, "address-agent");
    name.title = "Message @" + a.name;
    const label = a.provider === "codex" ? "Codex" : a.provider === "claude" ? "Claude" : a.provider;
    identity.append(name, node("small", label + " · " + a.project));
    const badge = stateLabel(state);
    head.append(portrait(a, room().agents), identity, node("span", badge, "state " + state));
    const details = node("details", null, "agent-details");
    details.append(node("summary", a.permission === "workspace-write" ? "Can edit" : "Read only"),
      node("small", a.machine + " · " + (a.model || "Default model")));
    card.append(head, details);
    if (badge === "Unavailable") card.append(node("div", unavailableReason(a, state), "agent-reason"));
    if (a.error) card.append(node("div", a.error, "agent-error"));
    const actions = node("div", null, "actions");
    if (a.session) {
      const tab = agentTab(a, true);
      const live = button("View progress", () => openTerminal(tab));
      live.disabled = !online() || !listed(tab);
      live.title = live.disabled ? "Waiting for progress on " + a.machine : tab.label + " on " + a.machine;
      actions.append(live);
    }
    if (a.terminal) {
      const exists = terminals(a).some(s => s.name === a.terminal);
      const shortcut = button("›_ " + a.terminal + (exists ? "" : " · Offline"),
        () => openTerminal(agentTab(a, false)), "terminal-link");
      shortcut.disabled = !exists || !online();
      shortcut.title = a.machine + " / " + a.terminal;
      actions.append(shortcut);
    }
    const attach = button(pinLabel(a), () => link(a), "attach");
    attach.disabled = locked();
    actions.append(attach);
    const start = state === "stopped";
    const control = button(start ? "Start" : "Stop", () => request(start ? "room_agent_start" : "room_agent_stop",
      { room_id: selected, agent_id: a.id }));
    control.disabled = locked() || state === "offline";
    const copy = button("Duplicate", () => edit("room_agent_add", null, a), "duplicate-agent");
    copy.disabled = locked();
    const remove = button("Remove", () => edit("room_agent_remove", a), "danger remove-agent");
    remove.disabled = locked();
    actions.append(copy, remove, control);
    card.append(actions);
    return card;
  }

  function empty(target, title, hint, label, click) {
    const box = node("div", null, "room-intro");
    box.append(node("div", "#", "room-mark"), node("h2", title), node("p", hint));
    if (click) {
      const action = button(label, click, "primary");
      action.disabled = locked();
      box.append(action);
    }
    target.replaceChildren(box);
  }
  function conversation(r) {
    const key = r.messages.length
      ? JSON.stringify([r.id, r.agents.map(a => a.id), r.messages])
      : JSON.stringify([r.id, r.agents.length, !!available().length, locked()]);
    if (key === historyKey) return;
    const same = history.dataset.room === r.id;
    const bottom = !same || stick || atBottom();
    const grew = same && r.messages.length > seen;
    seen = r.messages.length;
    const top = history.scrollTop;
    historyKey = key;
    history.dataset.room = r.id;
    if (r.messages.length) history.replaceChildren(...r.messages.map(m => message(m, r.agents)));
    else if (r.agents.length) empty(history, "Start a conversation", "Type @ to pick an agent, then write your message.");
    else if (available().length) empty(history, "Add your first agent", "Choose a machine, project and provider. Agents start when you message them.", "Add agent", el("add-agent").onclick);
    else empty(history, "Connect an agent", "Allow a project on a machine with a supported provider, then come back to add an agent.", "Set up a machine", () => navigate("machines"));
    history.scrollTop = bottom ? history.scrollHeight : top;
    stick = bottom;
    if (bottom) newer.hidden = true;
    else if (grew) newer.hidden = false;
  }
  // Follow the newest message only while the reader is at the bottom. A
  // resize (phone keyboard, growing message box) must not leave it behind.
  const newer = el("new-messages");
  let stick = true, seen = 0;
  function atBottom() {
    return history.scrollHeight - history.scrollTop - history.clientHeight < 64;
  }
  function toBottom() {
    history.scrollTop = history.scrollHeight;
    stick = true;
    newer.hidden = true;
  }
  history.addEventListener("scroll", () => {
    if (!history.clientHeight) return;
    stick = atBottom();
    if (stick) newer.hidden = true;
  }, { passive: true });
  newer.onclick = toBottom;
  if (window.ResizeObserver) new ResizeObserver(() => {
    if (stick && history.clientHeight) history.scrollTop = history.scrollHeight;
  }).observe(history);
  const picker = el("terminal-picker"), linkSelect = el("link-session");
  let linking;
  function isProgress(machine, session) {
    return /^room-[a-f0-9]{16}$/.test(session)
      || rooms.some(r => r.agents.some(a => a.machine === machine && a.session === session));
  }
  function terminals(a) {
    const machine = machines.find(m => m.name === a.machine);
    return machine && !machine.error
      ? machine.sessions.filter(s => !s.exited && !isProgress(machine.name, s.name)) : [];
  }
  function refreshLinks() {
    if (!linking) return;
    const a = room()?.agents.find(agent => agent.id === linking);
    if (!a) return picker.close();
    const list = terminals(a);
    const previous = linkSelect.value;
    options(linkSelect, [["", "Choose a session"], ...list.map(s => [s.name, s.name])], previous);
    el("save-link").disabled = locked() || !list.length;
    el("unlink").hidden = !a.terminal;
    el("unlink").disabled = locked();
    el("link-note").textContent = list.length
      ? "A shortcut only. Messages still go to the agent."
      : "No live sessions. Start Zellij on " + a.machine + " first.";
  }
  function pinLabel(a) {
    return a.terminal ? "Change pin" : "Pin a session";
  }
  function link(a) {
    linking = a.id;
    const action = pinLabel(a);
    el("link-heading").textContent = action + " for @" + a.name;
    el("save-link").textContent = action;
    el("link-machine").textContent = a.machine;
    linkSelect.replaceChildren();
    refreshLinks();
    linkSelect.value = a.terminal || "";
    picker.showModal();
  }
  function saveLink(terminal) {
    if (locked()) return;
    request("room_agent_terminal", { room_id: selected, agent_id: linking, terminal });
    picker.close();
  }
  el("link-form").onsubmit = e => { e.preventDefault(); saveLink(linkSelect.value); };
  el("unlink").onclick = () => saveLink("");
  el("cancel-link").onclick = () => picker.close();
  picker.onclose = () => { linking = null; };

  // Pins and progress follow the room snapshot. Only independent shortcuts
  // live in this browser tab. Switching rooms never attaches a session.
  const dock = el("room-terminals"), tabs = el("room-terminal-tabs"), sessionPicker = el("room-session");
  const independent = new Map();
  let terminalRoom, attached, terminalKey, terminalNotice = "";
  function agentTab(a, progress) {
    return {
      agent: a.id, name: a.name, machine: a.machine, session: progress ? a.session : a.terminal, progress,
      label: progress ? "@" + a.name + " progress" : "Pinned for @" + a.name,
    };
  }
  function listed(tab) {
    const host = machines.find(m => m.name === tab.machine);
    return host && !host.error && (tab.progress || !isProgress(tab.machine, tab.session))
      && host.sessions.some(s => s.name === tab.session && !s.exited);
  }
  function sameTab(a, b) {
    return !!b && a.machine === b.machine && a.session === b.session
      && a.agent === b.agent && a.progress === b.progress;
  }
  function detach(message = "") {
    if (attached) terms.close();
    attached = null;
    terminalNotice = message;
  }
  function leaveTerminals() {
    detach();
    terminalRoom = null;
    terminalKey = null;
    el("toggle-agents").setAttribute("aria-expanded", "false");
    dock.hidden = el("return-room").hidden = true;
    el("show-terminals").hidden = false;
    tabs.replaceChildren();
    sessionPicker.replaceChildren();
  }
  function detachTerminal() {
    if (!attached.agent) {
      const extra = independent.get(selected);
      independent.set(selected, extra.filter(t => !sameTab(t, attached)));
    }
    detach("Detached. Choose a terminal to view it again.");
    drawTerminals(room());
    el("return-room").focus({ preventScroll: true });
  }
  function openTerminal(tab) {
    if (!room() || view !== "rooms") return;
    terminalRoom = selected;
    el("toggle-agents").setAttribute("aria-expanded", "false");
    el("show-terminals").hidden = true;
    dock.hidden = el("return-room").hidden = false;
    terminalNotice = "";
    if (tab && !tab.agent) {
      const extra = independent.get(selected) || [];
      if (!extra.some(t => sameTab(t, tab))) independent.set(selected, [...extra, tab]);
    }
    attached = tab;
    drawTerminals(room());
    if (attached) {
      terms.open(tab.machine, tab.session, null, {
        label: tab.agent && !tab.progress ? "@" + tab.name + " pin" : tab.label || "Independent",
        progress: tab.progress, detach: detachTerminal,
      });
    }
    const focus = tabs.querySelector("[aria-pressed=true]") || tabs.querySelector(":enabled")
      || (sessionPicker.disabled ? el("return-room") : sessionPicker);
    focus.focus({ preventScroll: true });
    focus.scrollIntoView({ block: "nearest" });
  }
  el("show-terminals").onclick = () => openTerminal();
  el("return-room").onclick = () => {
    leaveTerminals();
    render();
    (el("room-compose").hidden ? el("show-terminals") : draft).focus({ preventScroll: true });
  };

  function drawTerminals(r) {
    if (dock.hidden) return;
    if (view !== "rooms" || terminalRoom !== r?.id) return leaveTerminals();
    const items = [];
    for (const a of r.agents) {
      if (a.session) items.push(agentTab(a, true));
      if (a.terminal) items.push(agentTab(a, false));
    }
    const sessions = new Map();
    for (const m of machines) {
      for (const s of terminals({ machine: m.name })) {
        if (!items.some(t => t.machine === m.name && t.session === s.name)) {
          sessions.set(s.name + " on " + m.name, { machine: m.name, session: s.name });
        }
      }
    }
    const extra = independent.get(selected);
    if (extra) {
      // Keep shortcuts through an outage. Only a fresh list can confirm an exit.
      const kept = extra.filter(t => {
        const host = machines.find(m => m.name === t.machine);
        return !host?.reported || host.error || listed(t);
      });
      independent.set(selected, kept);
      items.push(...kept);
    }
    if (online() && attached) {
      const host = machines.find(m => m.name === attached.machine);
      const agent = r.agents.find(a => a.id === attached.agent);
      if (!host || (attached.progress && agent?.state === "offline")) {
        detach(attached.machine + " went offline. Reconnect it or choose another terminal.");
      } else if (attached.progress && (agent?.session !== attached.session || !listed(attached))) {
        detach("Progress ended. Check the conversation for the result.");
      } else if (attached.agent && !items.some(t => sameTab(t, attached))) {
        detach("The pin changed. Choose a terminal.");
      } else if (!listed(attached)) {
        detach(attached.session + " became unavailable on " + attached.machine + ".");
      }
    }
    // An unrelated room message must not reset keyboard focus or a native picker.
    const available = items.map(t => online() && listed(t));
    const key = JSON.stringify([items, available, attached, [...sessions.keys()], online(), !!machines.length, terminalNotice]);
    if (key === terminalKey) return;
    terminalKey = key;
    options(sessionPicker, [["", sessions.size ? "Open a session" : "No other sessions"],
      ...Array.from(sessions.keys(), label => [label, label])], "");
    sessionPicker.disabled = !online() || !sessions.size;
    sessionPicker.onchange = () => {
      const picked = sessions.get(sessionPicker.value);
      sessionPicker.value = "";
      if (picked) openTerminal(picked);
    };
    tabs.replaceChildren(...items.map((t, i) => {
      const b = button("", () => openTerminal(t));
      b.disabled = !available[i];
      b.setAttribute("aria-pressed", String(sameTab(t, attached)));
      const title = t.agent ? "@" + t.name + (t.progress ? "" : " · Pin") : t.session;
      const detail = b.disabled ? "Offline" : t.progress ? "Progress" : t.agent ? t.session : "";
      b.append(node("span", title), node("small", [detail, t.machine].filter(Boolean).join(" · ")));
      b.title = [t.label, t.session, t.machine].filter(Boolean).join(" · ");
      b.setAttribute("aria-label", b.title);
      return b;
    }));
    el("room-terminal-empty").textContent = !online() ? "Waiting for Tether. Your draft stays in this tab."
      : terminalNotice || (!machines.length ? "No computers connected. Connect one under Machines."
      : available.some(Boolean) || sessions.size ? "Choose a terminal to view it here. Typing starts off."
      : "No live sessions. Choose New terminal or start Zellij on a connected computer.");
  }

  function render() {
    feedback();
    const r = room();
    drawTerminals(r);
    // On reconnect, wait for fresh room and session snapshots before reopening.
    if (attached && online()) terms.reopen(true);
    attention();
    for (const id of ["new-room", "rename-room", "delete-room", "add-agent"]) el(id).disabled = locked();
    markRead(r);
    const roomList = el("room-list"), had = roomList.contains(document.activeElement) && document.activeElement.dataset.room;
    let total = 0;
    roomList.replaceChildren(...ordered().map(item => {
      const b = button("", () => select(item.id));
      b.dataset.room = item.id;
      b.setAttribute("aria-current", String(item === r));
      b.append(node("span", item.title, "room-title"));
      const active = item.agents.filter(a => a.state === "working").length;
      const label = active && online() ? active + " working"
        : item.agents.some(a => a.state === "question") ? "Needs input" : "";
      if (label) b.append(node("small", label));
      const count = unread(item);
      total += count;
      if (count) {
        b.append(node("span", capped(count), "unread"));
        b.setAttribute("aria-label", [item.title, label, count + " unread"].filter(Boolean).join(", "));
      }
      return b;
    }));
    if (had) [...roomList.children].find(b => b.dataset.room === had)?.focus();
    document.title = total ? "(" + capped(total) + ") Tether" : "Tether";
    el("room-detail").hidden = !r;
    el("room-empty").hidden = !!r;
    questions(r);
    if (!r) {
      if (!ready || selected) empty(el("room-empty"), "Waiting for rooms", "Your rooms will appear when Tether syncs.");
      else empty(el("room-empty"), "Create your first room", "Bring your agents and terminals together for one project.", "Create room", el("new-room").onclick);
      return;
    }
    if (picker.open) refreshLinks();
    el("room-name").textContent = r.title;
    el("toggle-agents").textContent = "Agents (" + r.agents.length + ")";
    el("agents").replaceChildren(...r.agents.map(agentCard));
    el("add-agent").textContent = available().length ? "+ Add agent" : "Set up machine";
    el("room-compose").hidden = !r.agents.length;
    drawChips(r);
    compose();
    if (menu) openMenu(menu.mode);
    if (view === "rooms") conversation(r);
  }

  // The one way to answer a flagged question. The room card and Needs input
  // both use it, so a reply typed in either is the same draft.
  function replyBox(r, a, focus) {
    const reply = node("textarea");
    reply.dataset.question = a.question_id;
    reply.setAttribute("aria-label", "Reply to @" + a.name + " in " + r.title);
    reply.maxLength = 32768;
    reply.placeholder = "Reply to @" + a.name;
    reply.value = answers.get(a.question_id) || "";
    const answer = button("Reply", () => {
      if (!locked() && reply.isConnected && reply.value.trim()) {
        request("room_answer", {room_id:r.id,agent_id:a.id,question_id:a.question_id,text:reply.value.trim()});
      }
    }, "primary");
    const enabled = () => {
      answer.disabled = !a.question_id || status(a) === "offline" || !reply.value.trim() || locked();
    };
    reply.enable = enabled;
    // Copy the text into the other box without redrawing the one being typed in.
    reply.oninput = () => {
      answers.set(a.question_id, reply.value);
      enabled();
      for (const other of document.querySelectorAll("textarea[data-question]")) {
        if (other !== reply && other.dataset.question === a.question_id) {
          other.value = reply.value;
          other.enable?.();
        }
      }
    };
    if (status(a) === "offline") answer.textContent = "Machine offline";
    enabled();
    if (focus && focus.dataset.question === a.question_id) queueMicrotask(() => {
      reply.focus();
      reply.setSelectionRange(focus.selectionStart, focus.selectionEnd);
    });
    return [reply, answer];
  }
  function focused(box) {
    const active = document.activeElement;
    return box.contains(active) && active.dataset.question ? active : null;
  }
  function waiting(r) {
    const order = new Map(r.messages.map((m, i) => [m.id, i]));
    const at = a => order.get(a.question_id) ?? Infinity;
    return r.agents.filter(a => a.state === "question" && a.question).sort((x, y) => at(x) - at(y));
  }
  // Questions in the open room, docked above the message box. A card is
  // rebuilt from room state, so it leaves as soon as its question is not current.
  const narrow = matchMedia("(max-width: 720px)"), expanded = new Set();
  let questionsKey;
  narrow.addEventListener?.("change", () => {
    fit();
    render();
  });
  // On a phone the keyboard shrinks the visual viewport, not the layout one.
  // Size the open room to what is visible, and drop it all when leaving.
  const viewport = window.visualViewport, root = document.documentElement;
  function fit() {
    if (!narrow.matches || view !== "rooms") {
      for (const name of ["--room-height", "--room-top"]) root.style.removeProperty(name);
      delete root.dataset.roomView;
      delete root.dataset.keyboard;
      return;
    }
    root.dataset.roomView = "";
    // Leave pinch zoom to the browser. A keyboard changes height, not scale.
    if (!viewport || Math.abs(viewport.scale - 1) > 0.01) return;
    root.style.setProperty("--room-height", viewport.height + "px");
    root.style.setProperty("--room-top", viewport.offsetTop + "px");
    root.toggleAttribute("data-keyboard", root.clientHeight - viewport.height > 120);
  }
  viewport?.addEventListener("resize", fit);
  viewport?.addEventListener("scroll", fit);
  // The phone message box grows with its text; CSS caps it, then it scrolls.
  function grow() {
    if (!narrow.matches) return draft.style.removeProperty("height");
    if (!draft.offsetParent) return;
    const follow = stick;
    draft.style.height = "auto";
    draft.style.height = draft.scrollHeight + "px";
    if (follow) history.scrollTop = history.scrollHeight;
  }
  function questions(r) {
    const box = el("room-questions");
    const list = online() && r ? waiting(r) : [];
    for (const id of expanded) if (!list.some(a => a.question_id === id)) expanded.delete(id);
    // Skip unchanged redraws so a phone keyboard and caret stay put while typing.
    const key = JSON.stringify([r?.id, list.map(a => [a.id, a.name, a.question_id, a.question, status(a)]),
      locked(), narrow.matches, r?.agents.map(a => a.id)]);
    if (key === questionsKey) return;
    questionsKey = key;
    const focus = focused(box), top = box.scrollTop;
    box.replaceChildren(...list.map(a => {
      const card = node("details", null, "question-card");
      card.open = !narrow.matches || expanded.has(a.question_id);
      card.ontoggle = () => {
        if (!narrow.matches) return;
        if (card.open) expanded.add(a.question_id);
        else expanded.delete(a.question_id);
      };
      const words = a.question.replace(/\s+/g, " ").trim();
      const summary = node("summary");
      summary.append(node("strong", "@" + a.name + " needs input"), node("span", words, "question-preview"));
      const head = node("div", null, "room-row");
      const label = node("div", null, "identity");
      label.append(node("strong", "@" + a.name), node("small", "Needs input"));
      const jump = button("See in chat", () => {
        const turn = [...history.querySelectorAll(".turn")].find(t => t.dataset.message === a.question_id);
        if (!turn) return;
        turn.scrollIntoView({ block: "center", behavior: "smooth" });
        turn.classList.remove("flash");
        void turn.offsetWidth;
        turn.classList.add("flash");
      }, "see-in-chat");
      head.append(portrait(a, r.agents), label, jump);
      const [reply, answer] = replyBox(r, a, focus);
      const actions = node("div", null, "actions");
      actions.append(answer);
      card.append(summary, head, prose(a.question), reply, actions);
      return card;
    }));
    box.hidden = !list.length;
    box.scrollTop = top;
  }
  function attention() {
    const list = el("waiting");
    if (online()) {
      const visible = new Set(rooms.flatMap(r => r.agents.map(a => a.question_id)));
      for (const key of answers.keys()) if (!visible.has(key)) answers.delete(key);
    }
    const focus = focused(list);
    list.replaceChildren();
    let count = machines.reduce((n, m) => n + (m.prompts?.length || 0), 0);
    if (online()) for (const r of rooms) for (const a of r.agents) {
      if (!["waiting", "question"].includes(a.state)) continue;
      count++;
      const card = node("article", null, "room-card");
      const head = node("div", null, "room-row");
      const label = node("div", null, "identity");
      label.append(node("strong", "@" + a.name), node("small", r.title + " · " + a.machine));
      head.append(portrait(a, r.agents), label, button("Open room", () => select(r.id, a.id)));
      card.append(head);
      if (a.question) card.append(prose(a.question), ...replyBox(r, a, focus));
      if (a.session) card.append(button("View progress", () => openLive(a.machine, a.session)));
      list.append(card);
    }
    el("input-count").textContent = count || "";
    el("input-shortcut").hidden = !count || view === "input";
    el("input-shortcut").textContent = count + " need" + (count === 1 ? "s" : "") + " input";
    el("attention-note").textContent = !online() ? "Waiting for a connection." : count
      ? ""
      : "Nothing needs your input. Agent questions and Git editor prompts appear here.";
  }
  function updateMachines(payload) {
    const next = payload?.machines || [];
    const changed = JSON.stringify(machines.map(m => [m.name, m.projects, m.providers, m.error, m.prompts, m.sessions.map(s => [s.name, s.exited])]))
      !== JSON.stringify(next.map(m => [m.name, m.projects, m.providers, m.error, m.prompts, m.sessions.map(s => [s.name, s.exited])]));
    machines = next;
    if (picker.open) refreshLinks();
    prompts(machines);
    el("machines").replaceChildren(...machines.map(m => {
      const card = node("article", null, "room-card");
      card.append(node("strong", m.name), node("small", [m.transport, m.sessions.length + " sessions"].filter(Boolean).join(" · ")),
        node("div", "Projects · " + (m.projects?.join(", ") || "None allowed")),
        node("div", "Providers · " + (m.providers?.join(", ") || "None available")),
        node("div", "New terminals · " + (m.create ? "Allowed" : "Off")));
      if (m.error) card.append(node("div", m.error, "agent-error"));
      return card;
    }));
    if (!machines.length) el("machines").append(node("p", connected ? "No machines connected." : "Waiting for the server."));
    if (changed && modal.open && ["room_agent_add", "room_create"].includes(operation)) {
      // With nothing listed before, the first machine to connect is a default,
      // not a switch. A notice means an earlier choice was lost.
      const fresh = !fields.machine.options.length && !notice;
      const pinned = fields.terminal.value;
      const previous = [fields.machine, fields.project, fields.provider].map(input => input.value);
      loadMachines();
      if (!fresh && previous.some((value, i) => value !== [fields.machine, fields.project, fields.provider][i].value)) {
        fields.machine.selectedIndex = -1;
        choices();
        readOnly();
        // Through notice, so the next render keeps it instead of clearing it.
        notice = "Machine availability changed. Select a machine " + (pinned ? "and terminal " : "") + "again.";
      }
      layout();
    }
    if (changed) render();
  }
  return {
    current: () => selected,
    isProgress,
    openTerminal,
    show(next) {
      view = next;
      el("workspace").hidden = ["chats", "terminals"].includes(next);
      for (const id of ["rooms", "machines", "input"]) el(id + "-view").hidden = next !== id;
      el("room-pane").hidden = next !== "rooms";
      fit();
      render();
    },
    welcome(payload) {
      connected = true;
      updateMachines(payload);
      send("rooms_list", {});
      render();
    },
    machines(payload) {
      updateMachines(payload);
    },
    frame(type, p) {
      if (type === "rooms_state") {
        rooms = p.rooms;
        ready = true;
        terms.checkProgress();
        keep(true);
        const ids = new Set(rooms.map(r => r.id));
        for (const id of drafts.keys()) if (!ids.has(id)) drafts.delete(id);
        for (const id of independent.keys()) if (!ids.has(id)) independent.delete(id);
        // Only text written before its recipient was removed stays blocked.
        // An empty draft forgets the removed agent and uses the default.
        for (const r of rooms) {
          const entry = drafts.get(r.id);
          const text = r.id === selected ? draft.value : entry?.text;
          if (entry?.to && !text?.trim() && !r.agents.some(a => a.id === entry.to)) delete entry.to;
        }
        if (!room()) {
          if (operation !== "room_create") modal.close();
          picker.close();
          el("toggle-agents").setAttribute("aria-expanded", "false");
          let last;
          try { last = sessionStorage.getItem("tether-room"); } catch {}
          selected = rooms.find(r => r.id === last)?.id || rooms.at(-1)?.id;
          draft.value = drafts.get(selected)?.text || "";
          if (!selected) {
            history.replaceChildren();
            historyKey = undefined;
            closeMenu();
          }
        }
        render();
      } else if (type === "room_ack" || type === "room_error") response(type, p);
    },
    reset() {
      connected = ready = false;
      uncertain();
      updateMachines();
      render();
    },
  };
}
