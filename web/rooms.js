import { createPrompts } from "./prompts.js?v=33";
import { agentProblem, createChooser, machineReason, portrait, providerName, providerNote, ready as usable } from "./agents.js?v=33";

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
  let rooms = [], machines = [], selected, view, operation, pending, failure;
  let connected = false, ready = false, historyKey, timer;
  const room = () => rooms.find(r => r.id === selected);
  const available = () => machines.filter(usable);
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

  // The agent form. Joining flows can reuse it with the same calls.
  const chooser = createChooser(form, {
    rooms: () => rooms, room,
    sessions: name => terminals({ machine: name }).map(s => s.name),
    setup() {
      modal.close();
      navigate("machines");
    },
    changed: () => feedback(),
  });
  let target;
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
    const agent = target && room()?.agents.find(a => a.id === target.id);
    const deleting = operation === "room_delete", editing = operation === "room_agent_update";
    if (modal.open && ((target && !agent) || (deleting && room()?.title !== shownTitle))) modal.close();
    const choosing = withAgent(), some = available().length;
    const problem = (choosing && some) || editing ? chooser.problem() : "";
    const blocked = deleting ? room()?.agents.some(mustStop) : editing ? agent?.state !== "idle" : agent && mustStop(agent);
    const warning = !blocked ? "" : editing ? "Wait until @" + target.name + " is ready before you save."
      : "Stop active agents first, including any awaiting input or confirmation.";
    el("room-submit").disabled = locked() || !!blocked || !!problem || (choosing && !some);
    const text = !modal.open ? "" : status || (pending ? "Waiting for confirmation…"
      : failure || warning || (choosing && some && chooser.notice()) || problem || "");
    // An unchanged message is not announced again.
    if (el("form-error").textContent !== text) el("form-error").textContent = text;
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
  function request(type, data, extra) {
    if (locked()) return;
    failure = "";
    pending = { type, payload: { ...data, request_id: uuid() }, raw: draft.value, ...extra };
    transmit();
  }
  function response(type, p) {
    if (!pending || p.request_id !== pending.payload.request_id) return;
    // A timed-out turn is recorded in the room. Its warning follows the
    // agent state so a late result can clear it without a manual dismissal.
    if (type === "room_error" && p.code !== "run_unconfirmed") {
      return finish((pending.before || "") + (p.message || "Request failed. Try again."));
    }
    const { type: action, payload, raw, pin } = pending;
    if (action === "room_answer") answers.delete(payload.question_id);
    if (action === "room_send") {
      const saved = drafts.get(payload.room_id);
      if (saved?.text === raw) saved.text = "";
      if (selected === payload.room_id && draft.value === raw) draft.value = "";
    }
    modal.close();
    finish();
    if (action === "room_create" || action === "room_agent_add") select(p.room_id, p.agent_id);
    // Adding takes no pin, so the chosen shortcut follows once the agent exists.
    if (pin) request("room_agent_terminal", { room_id: p.room_id, agent_id: p.agent_id, terminal: pin },
      { before: "@" + payload.name + " was added, but the terminal was not pinned. " });
  }

  // Create room can include its first agent. Add agent always has one.
  function withAgent() {
    return operation === "room_agent_add" || (operation === "room_create" && fields.start.value === "agent");
  }
  // Show the parts of the form that match the action and starting point.
  function layout() {
    const creating = operation === "room_create", choosing = withAgent(), missing = choosing && !available().length;
    const show = (id, on) => { el(id).hidden = el(id).disabled = !on; };
    show("start-field", creating);
    show("agent-fields", choosing && !missing);
    show("extra-fields", choosing && !missing);
    show("identity-fields", (choosing && !missing) || operation === "room_agent_update");
    el("no-machine").hidden = !missing;
    el("no-machine-title").textContent = machines.length ? "No connected machine is ready for agents." : "No machines connected.";
    el("no-machine-reasons").replaceChildren(...machines.map(m => {
      const item = node("li");
      item.append(node("strong", m.name), node("span", machineReason(m)));
      return item;
    }));
    el("no-machine-text").textContent = "An agent needs a connected machine with an allowed project and Codex or Claude Code installed."
      + (creating ? " You can create an empty room now and add the agent later." : "");
    modal.toggleAttribute("data-wide", creating || choosing);
  }
  // A refused form stays open to fix. Its message goes with the next change.
  form.onchange = () => {
    if (!pending) failure = "";
    layout();
    feedback();
  };
  modal.addEventListener("close", () => chooser.close());
  let shownTitle;
  // agent is the one to remove or edit, source is the one to duplicate.
  function edit(type, agent, source) {
    if (locked()) return;
    if (type === "room_agent_add" && !source && !available().length) return navigate("machines");
    operation = type;
    failure = "";
    form.reset();
    const adding = type === "room_agent_add", updating = type === "room_agent_update";
    target = agent;
    shownTitle = room()?.title;
    const destructive = type === "room_agent_remove" || type === "room_delete";
    const label = { room_agent_remove: "Remove agent", room_delete: "Delete room", room_agent_add: "Add agent",
      room_agent_update: "Save", room_create: "Create room" }[type] || "Rename room";
    el("modal-heading").textContent = destructive
      ? (agent ? "Remove @" + agent.name + " from “" : "Delete “") + shownTitle + "”?"
      : updating ? "Edit @" + agent.name : source ? "Duplicate @" + source.name : label;
    const note = el("room-consequences");
    note.hidden = !destructive;
    note.textContent = agent
      ? "Messages keep their original author. The agent name can be reused. Processes, files and terminals stay untouched."
      : "This permanently deletes the room, its agents and all its messages from Tether. Processes, files and terminals stay untouched.";
    el("room-submit").className = destructive ? "danger" : "primary";
    el("room-submit").textContent = label;
    el("title-field").hidden = fields.title.disabled = adding || updating || destructive;
    if (type === "room_rename") fields.title.value = room().title;
    if (adding || updating || type === "room_create") {
      chooser.open(adding ? "add" : updating ? "edit" : "create", agent || source);
    }
    layout();
    modal.showModal();
    form.scrollTop = modal.scrollTop = 0;
    feedback();
    (destructive ? el("room-cancel") : adding ? fields.machine : updating ? fields.role : fields.title).focus();
  }
  form.onsubmit = event => {
    event.preventDefault();
    if (!modal.open || el("room-submit").disabled) return;
    const say = text => { el("form-error").textContent = text; };
    const at = { room_id: selected };
    if (operation === "room_delete") return request(operation, at);
    if (operation === "room_agent_remove") return request(operation, { ...at, agent_id: target.id });
    if (operation === "room_agent_update") {
      const changes = chooser.changes();
      return changes ? request(operation, { ...at, agent_id: target.id, ...changes }) : modal.close();
    }
    const title = fields.title.value.trim();
    if (operation !== "room_agent_add" && !title) return say("Enter a room title.");
    if (operation === "room_rename") return request(operation, { title, ...at });
    if (!withAgent()) return request(operation, { title });
    if (chooser.nameProblem()) return say(chooser.nameProblem());
    const agent = chooser.agent(), terminal = chooser.terminal();
    if (operation === "room_agent_add") return request(operation, { ...agent, ...at }, { pin: terminal });
    request(operation, { title, agent: terminal ? { ...agent, terminal } : agent });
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
  for (const id of ["connect-from-rooms", "connect-machine"]) {
    el(id).onclick = () => {
      navigate("machines");
      terms.setup();
    };
  }

  function status(a) {
    if (online() && a.state === "unconfirmed") return a.state;
    if (!online() || agentProblem(a, machines)) return "offline";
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
      return agentProblem(a, machines);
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

  const opened = new Set(); // agent details left open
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
    identity.append(name, node("small", providerName(a.provider) + " · " + a.project));
    const badge = stateLabel(state);
    // A waiting question is one tap away from its reply box.
    const waits = state === "question" && a.question;
    const pill = waits ? button(badge, () => showQuestion(a)) : node("span", badge);
    pill.className = "state " + state;
    if (waits) pill.setAttribute("aria-label", badge + ". Go to the question from @" + a.name);
    head.append(portrait(a, room().agents), identity, pill);
    card.append(head);
    if (a.role) {
      const role = node("div", a.role, "agent-role");
      role.title = a.role;
      card.append(role);
    }
    const details = node("details", null, "agent-details"), facts = node("dl");
    details.open = opened.has(a.id);
    details.ontoggle = () => details.open ? opened.add(a.id) : opened.delete(a.id);
    for (const [term, value] of [["Machine", a.machine], ["Project", a.project], ["Agent", providerName(a.provider)],
      ["Profile", a.claude_profile], ["Model", a.model || "Default"], ["Permission", a.permission === "workspace-write" ? "Workspace write" : "Read only"],
      ["Reads", a.start_from === "latest" ? "Messages after it joined" : ""]]) {
      if (value) facts.append(node("dt", term), node("dd", value));
    }
    details.append(node("summary", (a.permission === "workspace-write" ? "Can edit" : "Read only") + " · " + a.machine), facts);
    card.append(details);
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
    if (chooser.supported()) {
      const change = button("Edit", () => edit("room_agent_update", a), "edit-agent");
      change.disabled = locked() || a.state !== "idle";
      change.title = a.state === "idle" ? "Change the role or icon" : "Role and icon can change when the agent is ready";
      actions.append(change);
    }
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
      ? JSON.stringify([r.id, r.agents.map(a => [a.id, a.icon]), r.messages])
      : JSON.stringify([r.id, r.agents.length, !!available().length, locked(), machines.map(m => [m.name, machineReason(m)])]);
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
    else empty(history, "Connect an agent", machines.length === 1
      ? machines[0].name + " is connected but not ready for agents. " + machineReason(machines[0])
      : machines.length ? "None of the connected machines is ready for agents. Machines shows what each one needs."
      : "Connect a machine with an allowed project and Codex or Claude Code, then come back to add an agent.",
      "Open Machines", () => navigate("machines"));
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
    chooser.refresh();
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
      locked(), narrow.matches, r?.agents.map(a => [a.id, a.icon])]);
    if (key === questionsKey) return;
    questionsKey = key;
    const focus = focused(box), top = box.scrollTop;
    box.replaceChildren(...list.map(a => {
      const card = node("details", null, "question-card");
      card.dataset.agent = a.id;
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
  // From an agent card to its question and reply box.
  function showQuestion(a) {
    el("toggle-agents").setAttribute("aria-expanded", "false");
    if (narrow.matches && !dock.hidden) leaveTerminals();
    const card = [...el("room-questions").children].find(c => c.dataset.agent === a.id);
    if (!card) return;
    card.open = true;
    card.scrollIntoView({ block: "nearest" });
    card.querySelector("textarea").focus({ preventScroll: true });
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
    const shape = list => JSON.stringify(list.map(m => [m.name, m.transport, m.projects, m.providers, m.error, m.prompts, m.provider_status,
      m.agent_options, m.claude_profiles, m.sessions.map(s => [s.name, s.exited])]));
    const changed = shape(machines) !== shape(next);
    machines = next;
    if (picker.open) refreshLinks();
    prompts(machines);
    el("machines").replaceChildren(...machines.map(m => {
      const card = node("article", null, "room-card");
      card.append(node("strong", m.name), node("small", [m.transport, m.sessions.length + " sessions"].filter(Boolean).join(" · ")),
        node("div", "Projects · " + (m.projects?.join(", ") || "None allowed. Agents need one. Terminals do not.")),
        ...["codex", "claude"].map(id => node("div", providerName(id) + " · " + providerNote(m, id))),
        ...(m.claude_profiles?.length ? [node("div", "Claude profiles · " + m.claude_profiles.join(", "))] : []),
        node("div", "New terminals · " + (m.create ? "Allowed" : "Off")));
      if (m.error) card.append(node("div", m.error, "agent-error"));
      return card;
    }));
    if (!machines.length) el("machines").append(node("p", connected ? "No machines connected." : "Waiting for the server."));
    chooser.machines(machines);
    if (changed && modal.open) layout();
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
