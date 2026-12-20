import { createPrompts } from "./prompts.js?v=16";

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

function message(m, agents) {
  const item = node("article", null, "turn");
  const by = node("div", null, "byline");
  const time = node("time", new Date(m.at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }));
  time.dateTime = m.at;
  time.title = new Date(m.at).toLocaleString();
  const to = m.author === "You" && agents.find(a => a.id === m.agent_id);
  by.append(node("strong", to ? "You → @" + to.name : m.author), time);
  item.append(by);
  const parts = m.text.split("```");
  parts.forEach((part, i) => {
    if (i % 2) {
      const pre = node("pre");
      pre.append(node("code", part.replace(/^[\w+.-]*\r?\n/, "")));
      item.append(pre);
    } else if (part.trim()) item.append(node("div", part.trim(), "prose"));
  });
  return item;
}

export function createRooms(send, navigate, openLive) {
  const draft = el("draft"), recipient = el("recipient"), history = el("history");
  const modal = el("room-modal"), form = el("room-form"), fields = form.elements;
  const prompts = createPrompts(el("git-input"), send, openLive);
  let rooms = [], machines = [], selected, view, operation, pending, failure;
  let connected = false, ready = false, historyKey, timer;
  const room = () => rooms.find(r => r.id === selected);
  const available = () => machines.filter(m => m.projects?.length && m.providers?.length && !m.error);
  const online = () => connected && ready;
  const locked = () => !online() || !!pending;

  // Keep unsent text out of persistent shared storage. Never replay on reconnect.
  const drafts = new Map(), answers = new Map();
  function save() {
    if (selected) drafts.set(selected, { text: draft.value, to: recipient.value });
  }
  function select(id, to) {
    save();
    selected = id;
    try { sessionStorage.setItem("tether-room", id); } catch {}
    draft.value = drafts.get(id)?.text || "";
    if (to && !draft.value) drafts.set(id, { text: "", to });
    el("toggle-agents").setAttribute("aria-expanded", "false");
    navigate("rooms");
    render();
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
    el("room-submit").disabled = locked() || (operation === "room_agent_add" && !available().length);
    el("form-error").textContent = modal.open ? status || (pending ? "Waiting for confirmation…" : failure || "") : "";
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
    if (type === "room_error") return finish(p.message || "Request failed. Try again.");
    const { type: action, payload, raw } = pending;
    if (action === "room_send") {
      answers.delete(payload.agent_id);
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
  }
  function loadMachines() {
    const before = fields.machine.value;
    options(fields.machine, available().map(m => [m.name, m.name]), before);
    if (before && before !== fields.machine.value) fields.machine.selectedIndex = -1;
    choices();
  }
  fields.machine.onchange = choices;
  function edit(type) {
    if (locked()) return;
    if (type === "room_agent_add" && !available().length) return navigate("machines");
    operation = type;
    failure = "";
    form.reset();
    const adding = type === "room_agent_add";
    const label = adding ? "Add agent" : type === "room_create" ? "Create room" : "Rename room";
    el("modal-heading").textContent = label;
    el("room-submit").textContent = label;
    el("title-field").hidden = fields.title.disabled = adding;
    el("agent-fields").hidden = el("agent-fields").disabled = !adding;
    if (type === "room_rename") fields.title.value = room().title;
    if (adding) {
      fields.machine.replaceChildren();
      loadMachines();
    }
    modal.showModal();
    feedback();
    (adding ? fields.name : fields.title).focus();
  }
  form.onsubmit = event => {
    event.preventDefault();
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
    request(operation, data);
  };
  el("room-cancel").onclick = () => modal.close();
  el("new-room").onclick = () => edit("room_create");
  el("rename-room").onclick = () => edit("room_rename");
  el("add-agent").onclick = () => edit("room_agent_add");
  el("toggle-agents").onclick = e => {
    const b = e.currentTarget;
    b.setAttribute("aria-expanded", String(b.getAttribute("aria-expanded") !== "true"));
  };
  el("input-shortcut").onclick = () => navigate("input");
  el("connect-from-rooms").onclick = () => {
    navigate("terminals");
    if (el("setup").hidden) el("connect-machine").click();
    else el("machine").focus();
  };

  function status(a) {
    if (!online() || !machines.some(m => m.name === a.machine && m.projects?.includes(a.project) && m.providers?.includes(a.provider))) return "offline";
    return a.state === "offline" ? "error" : a.state;
  }
  function compose() {
    const { agent, error } = directed(room()?.agents || [], recipient.value, draft.value);
    if (agent && draft.value.trim().startsWith("@")) recipient.value = agent.id;
    const blocked = agent && !["idle", "error", "question"].includes(status(agent));
    el("room-send").disabled = locked() || !!error || blocked;
    el("draft-note").textContent = !online() ? "Offline. Draft kept in this tab."
      : blocked ? "@" + agent.name + " is " + status(agent) + "."
      : draft.value.trim() ? error || "Sending to @" + agent.name : "Only the selected agent will reply.";
    return agent;
  }
  draft.oninput = recipient.onchange = () => { save(); compose(); };
  draft.onkeydown = e => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing && !matchMedia("(pointer: coarse)").matches) {
      e.preventDefault();
      el("room-compose").requestSubmit();
    }
  };
  el("room-compose").onsubmit = e => {
    e.preventDefault();
    const agent = compose();
    if (el("room-send").disabled) return;
    const { text } = directed(room().agents, recipient.value, draft.value);
    recipient.value = agent.id;
    save();
    request("room_send", { room_id: selected, agent_id: agent.id, text });
  };

  function agentCard(a) {
    const card = node("article", null, "agent-card");
    const head = node("div", null, "room-row");
    const state = status(a);
    head.append(node("strong", "@" + a.name), node("span", state, "state " + state));
    card.append(head, node("small", [a.provider, a.model, a.permission].filter(Boolean).join(" · ")),
      node("small", a.machine + " / " + a.project));
    if (a.error) card.append(node("div", a.error, "agent-error"));
    const actions = node("div", null, "actions");
    if (a.session) {
      const live = button("View progress", () => openLive(a.machine, a.session));
      live.disabled = !online() || state === "offline";
      actions.append(live);
    }
    const start = state === "stopped";
    const control = button(start ? "Start" : "Stop", () => request(start ? "room_agent_start" : "room_agent_stop",
      { room_id: selected, agent_id: a.id }));
    control.disabled = locked() || state === "offline";
    actions.append(control);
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
      ? JSON.stringify([r.id, r.messages])
      : JSON.stringify([r.id, r.agents.length, !!available().length, locked()]);
    if (key === historyKey) return;
    const bottom = history.dataset.room !== r.id || history.scrollHeight - history.scrollTop - history.clientHeight < 64;
    const top = history.scrollTop;
    historyKey = key;
    history.dataset.room = r.id;
    if (r.messages.length) history.replaceChildren(...r.messages.map(m => message(m, r.agents)));
    else if (r.agents.length) empty(history, "Start a conversation", "Choose an agent below or type @name before your message.");
    else if (available().length) empty(history, "Add your first agent", "Choose a machine, project and provider. Agents start when you message them.", "Add agent", el("add-agent").onclick);
    else empty(history, "Connect an agent", "Allow a project on a machine with a supported provider, then come back to add an agent.", "Set up a machine", () => navigate("machines"));
    history.scrollTop = bottom ? history.scrollHeight : top;
  }
  function sessions(r) {
    const select = el("room-session");
    const entries = machines.filter(m => r?.agents.some(a => a.machine === m.name))
      .flatMap(m => m.sessions.filter(s => !/^room-[a-f0-9]{16}$/.test(s.name))
        .map(s => [JSON.stringify([m.name, s.name]), m.name + " / " + s.name]));
    el("room-sessions").hidden = !entries.length;
    if (select.dataset.entries === JSON.stringify(entries)) return;
    select.dataset.entries = JSON.stringify(entries);
    options(select, entries, select.value);
    el("open-session").onclick = () => { if (select.value) openLive(...JSON.parse(select.value)); };
  }
  function render() {
    feedback();
    const r = room();
    for (const id of ["new-room", "rename-room", "add-agent"]) el(id).disabled = locked();
    el("room-list").replaceChildren(...rooms.map(item => {
      const b = button(item.title, () => select(item.id));
      b.setAttribute("aria-current", String(item === r));
      const active = item.agents.filter(a => a.state === "working").length;
      if (active && online()) b.append(node("small", active + " working"));
      else if (item.agents.some(a => a.state === "question")) b.append(node("small", "Needs input"));
      return b;
    }));
    el("room-detail").hidden = !r;
    el("room-empty").hidden = !!r;
    if (!r) {
      if (!ready || selected) empty(el("room-empty"), "Waiting for rooms", "Your rooms will appear when Tether syncs.");
      else empty(el("room-empty"), "Create your first room", "Keep a project conversation in one place. Add agents and choose who gets each message.", "Create room", el("new-room").onclick);
      return;
    }
    sessions(r);
    el("room-name").textContent = r.title;
    el("toggle-agents").textContent = "Agents (" + r.agents.length + ")";
    el("agents").replaceChildren(...r.agents.map(agentCard));
    el("add-agent").textContent = available().length ? "+ Add agent" : "Set up machine";
    el("room-compose").hidden = !r.agents.length;
    options(recipient, r.agents.map(a => [a.id, "@" + a.name + " · " + (status(a))]), drafts.get(selected)?.to);
    compose();
    if (view === "rooms") conversation(r);
  }

  function attention() {
    const list = el("waiting");
    const focus = list.contains(document.activeElement) ? document.activeElement : null;
    list.replaceChildren();
    let count = machines.reduce((n, m) => n + (m.prompts?.length || 0), 0);
    if (online()) for (const r of rooms) for (const a of r.agents) {
      if (!["waiting", "question"].includes(a.state)) continue;
      count++;
      const card = node("article", null, "room-card");
      card.append(node("strong", r.title + " / @" + a.name), button("Open room", () => select(r.id, a.id)));
      if (a.question) {
        card.append(node("p", a.question));
        const reply = node("textarea");
        reply.dataset.agent = a.id;
        reply.placeholder = "Reply to @" + a.name;
        reply.value = answers.get(a.id) || "";
        reply.oninput = () => answers.set(a.id, reply.value);
        const answer = button("Reply", () => {
          if (!locked() && reply.value.trim()) request("room_send", {room_id:r.id,agent_id:a.id,text:reply.value.trim()});
        }, "primary");
        card.append(reply, answer);
        if (focus?.dataset.agent === a.id) queueMicrotask(() => {
          reply.focus();
          reply.setSelectionRange(focus.selectionStart, focus.selectionEnd);
        });
      }
      if (a.session) card.append(button("View progress", () => openLive(a.machine, a.session)));
      list.append(card);
    }
    el("input-count").textContent = count || "";
    el("input-shortcut").hidden = !count || view === "input";
    el("input-shortcut").textContent = count + " need" + (count === 1 ? "s" : "") + " input";
    el("attention-note").textContent = !online() ? "Waiting for a connection." : count
      ? "Reply to agent questions and Git prompts here."
      : "Nothing needs your input. Agent questions and Git editor prompts appear here.";
  }
  function updateMachines(payload) {
    const next = payload?.machines || [];
    const changed = JSON.stringify(machines.map(m => [m.name, m.projects, m.providers, m.error, m.prompts]))
      !== JSON.stringify(next.map(m => [m.name, m.projects, m.providers, m.error, m.prompts]));
    machines = next;
    sessions(room());
    prompts(machines);
    el("machines").replaceChildren(...machines.map(m => {
      const card = node("article", null, "room-card");
      card.append(node("strong", m.name), node("small", [m.transport, m.sessions.length + " sessions"].filter(Boolean).join(" · ")),
        node("div", "Projects · " + (m.projects?.join(", ") || "None allowed")),
        node("div", "Providers · " + (m.providers?.join(", ") || "None available")));
      if (m.error) card.append(node("div", m.error, "agent-error"));
      return card;
    }));
    if (!machines.length) el("machines").append(node("p", connected ? "No machines connected." : "Waiting for the server."));
    if (changed && modal.open && operation === "room_agent_add") {
      const previous = [fields.machine, fields.project, fields.provider].map(input => input.value);
      loadMachines();
      if (previous.some((value, i) => value !== [fields.machine, fields.project, fields.provider][i].value)) {
        fields.machine.selectedIndex = -1;
        choices();
        el("form-error").textContent = "Machine availability changed. Select a machine again.";
      }
    }
    if (changed) { attention(); render(); }
  }
  return {
    show(next) {
      view = next;
      el("workspace").hidden = ["chats", "terminals"].includes(next);
      for (const id of ["rooms", "machines", "input"]) el(id + "-view").hidden = next !== id;
      el("room-pane").hidden = next !== "rooms";
      attention();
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
        if (!room() && rooms.length) {
          let last;
          try { last = sessionStorage.getItem("tether-room"); } catch {}
          selected = rooms.find(r => r.id === last)?.id || rooms.at(-1).id;
        }
        attention();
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
