import { createPrompts, promptCoverage } from "./prompts.js?v=104";
import { agentProblem, createChooser, keepHelp, machineReason, providerHelp, providerName, providerNote, ready as usable } from "./agents.js?v=104";
import { button, el, node, same, uuid, visibleViewport } from "./dom.js?v=104";
import { createConversation } from "./conversation.js?v=104";
import { createFileCards } from "./filecards.js?v=104";
import { createTray } from "./filetray.js?v=104";
import { agentTab, createDock, tabTarget } from "./dock.js?v=104";
import { offersManagement } from "./management.js?v=104";
import { accent, needsIdentity, portrait, tone } from "./identity.js?v=104";
import { isUuid, itemLink, linkTo } from "./links.js?v=104";
import { createQuotes } from "./quotes.js?v=104";
import { createMembers, sessionMark } from "./members.js?v=104";
import { fullOf, heldOf, nowProblem, queueHint, queueOf } from "./queue.js?v=104";
import { addressedIds, memberActivity, openWait } from "./records.js?v=104";
import { attachmentStatus, createSessionChat, expired, linkedSession } from "./session-chat.js?v=104";
import { createReply } from "./reply.js?v=104";
import { createReuse } from "./reuse.js?v=104";
import { createRoomList, roomTag, statusOf } from "./roomlist.js?v=104";
import { createTabPicker, firstTabSession, roomTabs, sameTab } from "./room-tabs.js?v=104";
import { createRoomMenu } from "./roommenu.js?v=104";
import { createSetup, liveNames, PURPOSES, terminalAgent } from "./setup.js?v=104";
import { countText } from "./files.js?v=104";
import { excerpt, prose, sender } from "./turns.js?v=104";
import { usageOf } from "./usage.js?v=104";
import { quotaBadge, quotaSession } from "./quota.js?v=104";
import { createWork, roomActions } from "./work.js?v=104";

const chatAgents = r => (r?.agents || []).filter(a => a.kind !== "terminal");
const lastAddressed = (r, id) => r.messages.findLast(post => addressedIds(post).includes(id))?.id;
const memberLabels = { sending: "Sending", sent: "Sent", reading: "Picked up", working: "Working", waiting: "Awaiting reply", offline: "Offline" };

// Only the uninterrupted run of leading @words can address a message.
// Keep malformed words intact so an unknown address blocks the whole send.
function addressPrefix(raw) {
  const prefix = /^\s*@\S*(?:\s+@\S*)*/.exec(raw)?.[0];
  return prefix ? { names: prefix.trim().split(/\s+/), body: raw.slice(prefix.length).trimStart() }
    : { names: [], body: raw };
}

export function directed(agents, selected, raw) {
  const { names, body } = addressPrefix(raw);
  const targets = new Map();
  let unknown;
  for (const name of names) {
    const key = name.slice(1).toLowerCase();
    const a = agents.find(item => item.kind !== "terminal" && item.name.toLowerCase() === key);
    if (a) targets.set(a.id, a);
    else unknown ??= name;
  }
  return { to: names.length ? [...targets.values()] : selected, unknown, text: body.trim() };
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

// Changes an older server would ignore or refuse. Each is announced by name.
const ANNOUNCED = new Set(["room_update", "room_terminal_link", "room_terminal_replace", "room_terminal_unlink", "room_close",
  "room_reopen", "room_archive", "room_restore", "room_mark_read", "room_agent_pause", "room_agent_resume", "room_agent_permission", "room_note",
  "room_member_update", "room_member_invite", "room_member_revoke", "room_member_lead", "room_agent_request_approve", "room_agent_request_reject",
  "room_session_invite", "room_session_confirm", "room_member_message", "room_send_many"]);
// All a closed or archived room accepts. The server decides on each one.
const LIFE = new Set(["room_close", "room_reopen", "room_archive", "room_restore", "room_delete"]);
const REVISED = new Set([...LIFE, "room_rename", "room_terminal_link", "room_terminal_replace", "room_terminal_unlink"]);
REVISED.delete("room_delete");
const CONFIRM = {
  room_close: ["Close", "Close room", "New messages, agent changes and terminals stop here. The history, agents and details stay, and you can reopen the room."],
  room_reopen: ["Reopen", "Reopen room", "You can send messages and change the room again. Nothing starts until you send a message."],
  room_archive: ["Archive", "Archive room", "The room moves to Archived as read only history. Restore brings it back to Closed."],
  room_restore: ["Restore", "Restore room", "The room moves back to Closed. Reopen it there to work in it again."],
};

export function createRooms(send, navigation, openLive, terms, token) {
  const { address: bar, navigate, showView, openSidebar } = navigation;
  const draft = el("draft"), history = el("history");
  const sendTo = el("send-to"), list = el("mention-list"), chips = el("recipient-chips"), chosen = el("selected-recipients");
  const modal = el("room-modal"), form = el("room-form"), fields = form.elements;
  const prompts = createPrompts(el("git-input"), send, openLive);
  let rooms = [], machines = [], selected, view, operation, pending, failure;
  let connected = false, ready = false, timer;
  const room = () => rooms.find(r => r.id === selected);
  // The room a form is about. Its menu can name another one than the open room.
  let subject;
  const formRoom = () => rooms.find(r => r.id === subject);
  const available = () => machines.filter(usable);
  const online = () => connected && ready;
  // What this server announced on this connection. Broadcasts leave it alone.
  let features = new Set(), chatSettings;
  const supports = name => features.has(name);
  const isOpen = r => !!r && statusOf(r) === "open";
  // A missing first snapshot blocks room controls and typing restoration.
  // Repeat only the read, never an action that was awaiting confirmation.
  let snapshotTimer;
  function refresh() {
    clearTimeout(snapshotTimer);
    if (connected && !ready && !document.hidden) snapshotTimer = setTimeout(refresh, 15000);
    send("rooms_list", { features: true, members: true });
  }
  const locked = () => !online() || !!pending;
  function recipients(r) {
    const list = chatAgents(r);
    if (supports("room_member_message")) {
      for (const m of r?.members || []) {
        if (m.state === "joined") list.push({ ...m, provider: m.kind, sessionMember: true });
      }
    }
    return list;
  }

  // Keep unsent text out of persistent shared storage. Never replay on reconnect.
  const drafts = new Map(), answers = new Map();
  const saved = () => drafts.get(selected) || {};
  const invited = (r, id) => r?.members?.find(m => m.id === id && m.attachment && m.state === "invited" && !expired(m));
  let attachedId;
  // A single ID stays compatible with existing tabs. Never persist a draft.
  const recipientKey = id => "tether-recipient:" + id;
  function remember(to) {
    if (!selected) return;
    drafts.set(selected, { text: draft.value, to });
    if (isUuid(selected) && to?.length && to.every(isUuid)) {
      try { sessionStorage.setItem(recipientKey(selected), to.join(",")); } catch {}
    }
  }
  let reveal; // a room to show in the list once it is known
  // An empty selection means the draft was written for nobody. An agent
  // added later never gets that text unless the owner picks it.
  function save() {
    const { to } = saved();
    if (!draft.value.trim()) return remember(to?.length ? to : undefined);
    const agents = recipients(room());
    if (invited(room(), to?.[0]) && !agents.length) return remember([]);
    remember(to || agents.slice(0, 1).map(a => a.id));
  }
  // A draft written for a removed agent never moves to another one, even one
  // that reuses the name. The user must pick a recipient again.
  function selection(agents) {
    const { to } = saved();
    if (!to) return agents.slice(0, 1);
    const current = to.map(id => agents.find(a => a.id === id));
    return current.every(Boolean) ? current : [];
  }
  function select(id, to, target) {
    save();
    if (selected !== id) talk.leave();
    if (dock.shown()) dock.leave();
    openSaved = wanted = null;
    closeMenu();
    lost = false;
    notice();
    if (!target) {
      talk.unmark();
      bar.push({ room: id });
    }
    selected = id;
    try { sessionStorage.setItem("tether-room", id); } catch {}
    if (draft.value !== (drafts.get(id)?.text || "")) draft.value = drafts.get(id)?.text || "";
    if (to && !draft.value) remember([to]);
    el("toggle-agents").setAttribute("aria-expanded", "false");
    reveal = target?.filter ? null : id;
    showView("rooms");
    if (target?.filter) showList(target.filter);
    render();
  }

  // ---------- links ----------
  let wanted, lost = false, landed;
  function notice(text) {
    const box = el("link-notice");
    box.hidden = !text;
    box.replaceChildren(...(text ? [node("span", text), button("Dismiss", () => notice())] : []));
  }
  function showList(filter) {
    listTools.filter(filter);
    if (narrow.matches) openSidebar();
  }
  function clearRoom() {
    talk.leave();
    talk.clear();
    closeMenu();
    dock.leave();
    selected = openSaved = reveal = undefined;
    draft.value = "";
    el("toggle-agents").setAttribute("aria-expanded", "false");
  }
  // A link may arrive before a list, or while the server is reconnecting.
  // Only that same destination can consume later data.
  function follow() {
    if (!wanted || bar.waiting || wanted !== bar.current) return;
    const target = wanted, { room: id, message, bad } = target;
    const r = rooms.find(item => item.id === id);
    if (id && !r && !online()) return showView("rooms");
    wanted = null;
    if (!r) {
      save();
      clearRoom();
      lost = !!id || bad;
      showView("rooms");
      if (!lost) showList(target.filter || "open");
      notice(bad ? "This is not a complete room link, so nothing was opened. Copy it again."
        : id ? "The room in this link is not here. It may have been deleted, or the link belongs to another Tether." : "");
      if (id) wanted = target;
      return render();
    }
    if (dock.shown()) dock.leave();
    if (!message || matchMedia("(max-width: 1100px)").matches) aside();
    const found = message && r.messages.some(m => m.id === message);
    if (found) talk.want(target);
    else talk.unmark();
    select(id, undefined, target);
    if (target.tab || target.progress || target.panel === "terminals") {
      if (!dock.preview(target)) notice("This room is closed. Its terminals are unavailable.");
    }
    else if (["details", "results", "links"].includes(target.panel)) work.open(target.panel);
    else if (target.panel === "agents" || target.agent || target.request || target.member) revealPeople();
    locate(target);
  }
  function visit(target, pushed) {
    if (pushed) return bar.go(target);
    wanted = target;
    openSaved = null;
    follow();
  }
  function home() {
    let last;
    try { last = sessionStorage.getItem("tether-room"); } catch {}
    return room() || rooms.find(r => r.id === last) || rooms.filter(isOpen).at(-1) || rooms.at(-1);
  }

  // Mark the exact card again after redraws, but scroll only on arrival or
  // when a delayed result first appears. No action button is activated.
  function locate(target) {
    const t = target || bar.current;
    if (!t || t.view !== view || bar.waiting || wanted) return;
    const note = el("route-notice");
    document.querySelector("[data-linked]")?.removeAttribute("data-linked");
    let items, field, id, missing;
    if (view === "machines" && t.machine) {
      [items, field, id] = ["#machines [data-machine]", "machine", t.machine];
      missing = connected ? "This computer is unavailable. Check its connection or saved setup." : "Waiting for the computer list.";
    } else if (view === "input" && t.prompt) {
      [items, field, id] = ["#git-input [data-prompt]", "prompt", t.prompt];
      missing = connected ? "This Git prompt is no longer available. It may have been answered or the computer is offline." : "Waiting for Git prompts.";
    } else if (view === "input" && (t.question || t.agent)) {
      [items, field, id] = ["#waiting [data-ask]", t.question ? "ask" : "agent", t.question || t.agent];
      missing = online() ? "This question is no longer waiting for input." : "Waiting for questions.";
    } else if (view === "rooms" && room() && t.room === selected && !t.tab && !t.progress) {
      if (t.message) {
        if (!room().messages.some(m => m.id === t.message)) {
          if (landed !== null) notice("That message is no longer in this room. A room keeps only its latest messages.");
          landed = null;
        } else {
          if (landed === null && !target) { notice(); talk.show(t.message); }
          landed = t;
        }
        return;
      }
      if (t.question) {
        [items, field, id] = ["#room-questions [data-ask]", "ask", t.question];
        missing = online() ? "This question is no longer waiting for input." : "Waiting for questions.";
      } else if (t.agent || t.member || t.request) {
        field = t.agent ? "agent" : t.member ? "member" : "request";
        items = "#roster [data-" + field + "]";
        id = t[field];
        missing = "This " + (t.agent ? "agent" : t.member ? "invited session" : "agent request") + " is no longer in this room.";
      }
    }
    if (!items) {
      if (!t.bad) note.hidden = true;
      landed = undefined;
      return;
    }
    const matches = [...document.querySelectorAll(items)].filter(c => c.dataset[field] === id);
    const card = matches.length === 1 && matches[0];
    note.hidden = !!card;
    if (!card) {
      landed = null;
      note.textContent = missing;
      return;
    }
    card.setAttribute("data-linked", "");
    if (target || landed !== t) {
      if (card.matches("details")) card.open = true;
      card.scrollIntoView({ block: "center" });
      landed = t;
    }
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
      // A newer server also keeps one mark for all browsers.
      const ids = [saved[r.id], lastRead[r.id], r.read_id ?? undefined].filter(id => id !== undefined);
      next[r.id] = ids.length ? ids.reduce((a, b) => later(r, a, b)) : r.messages.at(-1)?.id || "";
    }
    return next;
  }
  function keep(prune) {
    lastRead = merged(prune);
    const text = JSON.stringify(lastRead);
    try { if (localStorage.getItem(READ) !== text) localStorage.setItem(READ, text); } catch {}
  }
  // The open room is read once its newest message is on screen.
  const watching = r => !!r && r === room() && view === "rooms" && !document.hidden
    && !dock.shown();
  const reading = r => watching(r) && talk.atNewest();
  function markRead(r) {
    if (!reading(r)) return;
    const id = r.messages.at(-1)?.id || "";
    talk.read();
    if (lastRead[r.id] !== id) {
      lastRead[r.id] = id;
      keep(false);
    }
    tellRead(r, id);
  }
  // Tell a newer server too. This is not one of the actions a person waits for:
  // it takes no lock, is sent once per message and its answer is not needed.
  const marked = new Map();
  function tellRead(r, id) {
    if (!id || !online() || !supports("room_mark_read") || !isOpen(r) || marked.get(r.id) === id || later(r, r.read_id, id) !== id || r.read_id === id) return;
    marked.set(r.id, id);
    send("room_mark_read", { request_id: uuid(), room_id: r.id, message_id: id });
  }
  function news(r) {
    const from = r.messages.findIndex(m => m.id === lastRead[r.id]);
    return r.messages.slice(from + 1).filter(m => sender(m).kind !== "owner");
  }
  const unread = r => reading(r) ? 0 : news(r).length;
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
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) clearTimeout(snapshotTimer);
    else if (connected && !ready) refresh();
    render();
  });

  // The agent form. Joining flows can reuse it with the same calls.
  let tabSession;
  const supportsTabs = () => supports("room_tabs");
  const tabs = field => createTabPicker(field, current => supportsTabs() ? roomTabs(machines, isProgress, rooms, current) : []);
  const chooser = createChooser(form, {
    rooms: () => rooms, room: formRoom,
    identity: () => supports("room_agent_identity"),
    tabs, isProgress, tabSession: () => tabSession,
    setup() {
      modal.close();
      navigate("machines");
    },
    changed() {
      if (modal.open && operation === "room_create") setup.suggestAgentTitle();
      feedback();
    },
  });
  const setup = createSetup(form, {
    chooser, room: formRoom,
    supports, online, locked, isOpen, when, isProgress, hosts: () => machines, rooms: () => rooms,
    refreshCatalog() { send("term_list", {}); refresh(); },
    inviteTab(t, add) {
      if (!chat.supported() || !supportsTabs() || locked() || document.hidden) return;
      if (!add) return createFromTab(t, null, true);
      if (subject !== selected || !isOpen(formRoom()) || !supports("room_agent_add_terminal")) return;
      const r = formRoom();
      const { name } = liveNames(t, [...r.agents, ...r.members || []].map(a => a.name));
      request("room_agent_add", { room_id: r.id, ...terminalAgent(t, name) }, { joinChat: true });
    },
    showMember(id) {
      const m = formRoom()?.members?.find(m => m.id === id && m.attachment);
      if (!m || subject !== selected || !isOpen(formRoom())) return;
      modal.close();
      if (m.state === "joined") messageSession(m);
      else chat.attachment(m);
    },
    supported: () => supports("room_update"),
    tabs, supportsTabs,
    names: () => [...formRoom()?.agents || [], ...formRoom()?.members || []].map(a => a.name),
    changed() {
      if (!pending) failure = "";
      layout();
      feedback();
    },
  });
  // Copying an agent of another room fills the same form for one more agent.
  let adding = false;
  function agentDefaults() {
    const r = formRoom();
    const machine = tabSession?.machine || r.machine || r.live_source?.machine;
    const sibling = r.agents.find(a => a.machine === machine && a.zellij_session && a.zellij_session === tabSession?.session);
    chooser.prefer(machine, (machine === r.machine && r.project) || sibling?.project || "");
    chooser.defaultName();
  }
  const reuse = createReuse(form, {
    rooms: () => rooms, room: formRoom, supported: chooser.supported,
    start(settings) {
      form.reset();
      chooser.open("add", settings, !!settings);
      if (!settings) agentDefaults();
    },
    changed() {
      failure = "";
      layout();
      feedback();
    },
  });
  let target, permission, asked, writeKey;
  const approving = () => operation === "room_agent_request_approve";
  // Write access from a request is confirmed for exactly the place shown.
  function writeProblem() {
    const box = el("write-field"), write = approving() && fields.permission.value === "workspace-write";
    const key = JSON.stringify(["machine", "project", "provider", "claude_profile", "permission"].map(k => fields[k].value));
    if (key !== writeKey) fields.confirm_write.checked = false;
    writeKey = key;
    box.hidden = box.disabled = !write;
    el("write-text").textContent = "Yes, it can change files in workspace " + fields.project.value + " on " + fields.machine.value + ".";
    return write && !fields.confirm_write.checked ? "Confirm that this agent can change files, or choose Read only." : "";
  }
  function mustStop(a) {
    return ["working", "waiting", "question", "unconfirmed"].includes(a.state);
  }
  function feedback() {
    if (roomsFor.open) checkChoice?.();
    const box = el("room-feedback");
    const host = el(view === "terminals" && (pending || failure) ? "term-view" : "workspace");
    if (box.parentNode !== host) host.prepend(box);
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
    const agent = target && (target.sessionMember ? formRoom()?.members : formRoom()?.agents)?.find(a => a.id === target.id);
    const deleting = operation === "room_delete", life = LIFE.has(operation), editing = operation === "room_agent_update";
    const changing = operation === "room_agent_permission";
    // A confirmation only counts for what it showed. A form for a room that
    // another browser closed goes away instead of being sent.
    if (modal.open && online() && ((target && !agent) || (life && (formRoom()?.title !== shownTitle || statusOf(formRoom()) !== shownStatus))
      || (changing && agent.permission !== permission)
      || (operation !== "room_create" && !life && !isOpen(formRoom())))) modal.close();
    const copied = modal.open && adding && withAgent() ? reuse.follow() : "";
    const choosing = withAgent() && (operation !== "room_create" || setup.agentDue()), some = available().length, renamed = operation === "room_rename" && formRoom() && formRoom().title !== shownTitle;
    const problem = ((choosing && some) || editing ? chooser.problem() : "") || (operation === "room_create" || addingSession() ? setup.problem() : addingTab() ? setup.tabProblem(false) : "")
      || (changing && agent ? agentProblem(agent, machines) : "") || (approving() && some ? writeProblem() : "") || copied;
    const blocked = life ? ["room_delete", "room_close", "room_archive"].includes(operation) && formRoom()?.agents.some(mustStop)
      : operation === "appearance" ? !supports(target.sessionMember ? "room_member_update" : "room_agent_appearance")
        || (target.sessionMember && agent?.state !== "joined")
      : editing ? agent?.state !== "idle" || queueOf(agent).length : changing ? agent?.state !== "idle" || agent.paused || queueOf(agent).length
      : agent && (mustStop(agent) || (operation === "room_agent_remove" && queueOf(agent).length));
    const parked = bar.waiting ? "Close this window to open the link." : "";
    const warning = renamed ? "Now called “" + formRoom().title + "” in another browser. Rename replaces that title."
      : !blocked ? "" : operation === "appearance" ? "Appearance editing is unavailable."
      : queueOf(agent).length ? "Run or remove @" + target.name + "'s queued messages first."
      : editing || changing ? "Wait until @" + target.name + " is ready" + (agent?.paused ? " and not paused" : "") + " before you save."
      : "Stop active agents first, including any awaiting input or confirmation.";
    el("room-submit").disabled = locked() || !!blocked || !!problem || (choosing && !some);
    const text = !modal.open ? "" : status || (pending ? "Waiting for confirmation…"
      : failure || parked || warning || copied || (choosing && some && chooser.notice()) || problem || "");
    // An unchanged message is not announced again.
    if (el("form-error").textContent !== text) el("form-error").textContent = text;
  }
  function finish(error) {
    clearTimeout(timer);
    const { fail, settled } = pending || {};
    pending = null;
    if (error) fail?.(error);
    settled?.();
    failure = error;
    render();
  }
  function uncertain() {
    if (!pending) return;
    pending.uncertain = true;
    if (modal.open) modal.close();
    render();
  }
  // The last check before anything leaves this page, including a Retry.
  function refused(type, payload) {
    const r = rooms.find(item => item.id === payload.room_id);
    if (r && !isOpen(r) && !LIFE.has(type)) return "“" + r.title + "” is " + statusOf(r) + ", so nothing was sent. Reopen it to make changes.";
    return "";
  }
  const unsupported = (type, payload) => (ANNOUNCED.has(type) && !supports(type))
    || (type.startsWith("room_queue_") && !supports("room_queue"))
    || (payload.send_now && !supports("room_send_now"))
    || (payload.attach && !supports("room_attach_session"))
    || (!supportsTabs() && ((payload.agent || payload).tab || (payload.agent || payload).kind === "terminal"))
    || (!supports("room_agent_identity") && needsIdentity(payload.agent || payload))
    || (type === "room_create" && "purpose" in payload && !supports("room_update"));
  function transmit() {
    clearTimeout(timer);
    const stop = refused(pending.type, pending.payload);
    if (stop) return finish(stop);
    if (unsupported(pending.type, pending.payload)) return uncertain();
    pending.uncertain = false;
    if (!send(pending.type, pending.payload)) return uncertain();
    timer = setTimeout(uncertain, 15000);
    render();
  }
  function request(type, data, extra) {
    if (locked()) return false;
    failure = refused(type, data) || (unsupported(type, data) ? "This Tether server does not support that yet. Nothing was sent." : "");
    if (failure) {
      render();
      return false;
    }
    if (REVISED.has(type) && supports("room_update")) data = { ...data, expected_revision: rooms.find(r => r.id === data.room_id).revision };
    pending = { type, payload: { ...data, request_id: uuid() }, raw: draft.value, ...extra };
    transmit();
    return true;
  }
  function response(type, p) {
    if (!pending || p.request_id !== pending.payload.request_id) return;
    // A timed-out turn is recorded in the room. Its warning follows the
    // agent state so a late result can clear it without a manual dismissal.
    if (type === "room_error" && p.code !== "run_unconfirmed") {
      // The room moved on. Show the newest state before another try.
      if (["stale_request", "invalid_start_from", "name_conflict", "stale_revision", "stale_permission", "room_closed", "invalid_transition", "terminal_conflict", "session_unavailable", "session_in_room"].includes(p.code)) refresh();
      return finish((pending.before || "") + (p.message || "Request failed. Try again."));
    }
    const { type: action, payload, raw, done, quote, focus, direct, joinChat, stay } = pending;
    const here = !bar.waiting && !wanted && !document.hidden && (direct
      ? view === "terminals" && bar.current === direct && !document.querySelector("dialog[open]")
      : view === "rooms" && (modal.open || focus));
    done?.(p);
    if (action === "room_create" && !direct) setup.saved(payload);
    if (action === "room_answer") answers.delete(payload.question_id);
    if (pending.after?.size) {
      if (pending.after.has(attachedId)) attachedId = null;
      // A receipt normally arrives just before the room snapshot. A retry can
      // instead acknowledge a post that is already in the room, even answered.
      const r = rooms.find(item => item.id === payload.room_id);
      if (p.message_id && r && !r.messages.some(item => item.id === p.message_id) && !pending.uncertain) {
        receipt = { room_id: r.id, after: pending.after, until: Date.now() + 15000 };
      }
    }
    if (["room_send", "room_send_many", "room_note", "room_member_message"].includes(action)) written(payload.room_id, raw, quote);
    let warning;
    if (action === "room_send_many" && p.code === "run_unconfirmed") {
      const names = pending.to.filter(a => p.uncertain_ids?.includes(a.id)).map(a => "@" + a.name);
      warning = "Delivery unconfirmed" + (names.length ? " for " + names.join(", ") : "") + ". Check the room and project before sending again.";
    }
    modal.close();
    finish(warning);
    // Join again keeps its own dialog open, wherever the owner started it.
    if (stay || bar.waiting) return;
    if (payload.attach) {
      if (p.room_id && p.member_id) {
        attachedId = p.member_id;
        select(p.room_id, p.member_id);
        history.focus({ preventScroll: true });
      }
      return;
    }
    if (action === "room_create" || action === "room_agent_add") {
      const a = payload.agent || payload;
      if (a.kind === "terminal") {
        if (!here) return;
        bar.push(joinChat ? { room: p.room_id } : tabTarget(p.room_id, agentTab({ ...a, id: p.agent_id }, false)));
        select(p.room_id, undefined, true);
        openSaved = { room: p.room_id, id: p.agent_id, ...a, joinChat };
        followSaved(true);
      } else if (action === "room_agent_add") {
        if (selected !== payload.room_id || p.room_id !== selected || view !== "rooms" || wanted) return;
        attachedId = null;
        select(p.room_id, p.agent_id);
        if (p.agent_id && here) {
          openSaved = { room: p.room_id, id: p.agent_id, managed: true };
          followSaved(true);
        }
      } else select(p.room_id, p.agent_id);
    } else if (here && focus && selected === payload.room_id) {
      openSaved = { room: selected, id: payload.agent_id, machine: focus, terminal: payload.terminal, tab: payload.tab };
      followSaved(true);
    }
  }

  // The room has this text now. Anything typed since then stays.
  function written(id, raw, quote) {
    const saved = drafts.get(id);
    if (saved?.text === raw) {
      saved.text = "";
      if (!saved.to?.length) delete saved.to;
    }
    if (selected === id && draft.value === raw) draft.value = "";
    quotes.sent(quote);
    if (selected === id) talk.own();
  }

  // Create room can include its first agent. Add agent always has one.
  const canAdd = () => available().length || supportsTabs() || setup.catalog.supported();
  const addingTab = () => adding && fields.agent_kind.value === "live";
  const addingSession = () => adding && setup.catalog.on();
  function withAgent() {
    return (operation === "room_agent_add" && !addingTab() && !addingSession()) || approving() || (operation === "room_create" && setup.joins());
  }
  // Show the parts of the form that match the action and starting point.
  function layout() {
    const creating = operation === "room_create", choosing = withAgent() && (!creating || setup.choosing()), missing = choosing && !available().length;
    const show = (id, on) => { el(id).hidden = el(id).disabled = !on; };
    const first = setup.layout(creating, adding);
    if (!choosing && operation !== "room_agent_update") el("provider-field").before(el("destination-field"));
    show("agent-kind", adding && (supportsTabs() || setup.catalog.supported() || addingSession() || addingTab()));
    show("agent-kind-note", choosing && !chooser.hasDestination());
    if (choosing) {
      const linked = !creating && firstTabSession(formRoom());
      el("agent-room-session").textContent = linked ? linked.session + " · " + linked.machine : "None linked";
    }
    show("use-running-session", adding && choosing && setup.catalog.supported());
    if (creating || adding) {
      const showTitle = first || !!setup.catalog.savedRoom();
      show("title-field", showTitle);
      fields.title.disabled = !showTitle;
      // Replacing the label on field blur cancels the click in WebKit.
      const submit = el("room-submit"), caption = setup.catalog.savedRoom() ? "Attach session to room"
        : adding ? addingTab() ? "Save and open shortcut" : "Add agent"
        : setup.catalog.on() ? "Create room and attach session" : setup.last() ? "Create room" : "Next";
      if (submit.textContent !== caption) submit.textContent = caption;
    }
    show("reuse-field", adding && choosing && !missing && reuse.offered());
    show("agent-fields", choosing && !missing);
    const editPin = operation === "room_agent_update" && supportsTabs() && !chooser.hasDestination();
    show("extra-fields", (choosing && !missing) || editPin);
    show("pin-field", editPin);
    show("model-field", !editPin);
    el("start-note").hidden = editPin;
    if (editPin) {
      el("history-field").hidden = true;
      el("more-fields").open = true;
      el("more-summary").textContent = "Terminal tab";
    }
    show("ask-field", approving() && !missing);
    show("write-field", false);
    if (approving() && !missing) writeProblem();
    show("identity-fields", (choosing && !missing) || operation === "room_agent_update" || operation === "appearance");
    el("agent-role").closest(".field").hidden = operation === "appearance";
    el("no-machine").hidden = !missing;
    el("no-machine-title").textContent = machines.length ? "No connected machine is ready for agents." : "No machines connected.";
    keepHelp(el("no-machine-reasons"), machines.map(m => {
      const item = node("li");
      item.append(node("strong", m.name));
      if (m.error || !m.projects?.length) item.append(node("span", machineReason(m)));
      else item.append(...providerLines(m, "span"));
      return item;
    }));
    el("no-machine-text").textContent = "An agent needs a connected machine with an allowed project and Codex or Claude Code installed."
      + (creating ? " You can create an empty room now and add the agent later." : "");
    modal.toggleAttribute("data-wide", creating || choosing || adding || operation === "room_agent_update");
    modal.toggleAttribute("data-creating", creating || adding);
  }
  // A refused form stays open to fix. Its message goes with the next change.
  form.onchange = () => {
    if (!pending) failure = "";
    layout();
    feedback();
  };
  modal.addEventListener("close", () => {
    if (modal.open) return; // already opened again, so this is the earlier form
    if (operation === "room_create") setup.keep();
    chooser.close();
  });
  let shownTitle, shownStatus;
  // agent is the one to remove or edit, source is the one to duplicate.
  // session scopes Add agent to a shared session in Work.
  // request is a pending suggestion to turn into an agent.
  function edit(type, agent, source, session, request, at = selected) {
    if (locked()) return;
    subject = at;
    if (type !== "room_create" && !LIFE.has(type) && !isOpen(formRoom())) return;
    if (type === "room_agent_add" && !source && !canAdd()) return navigate("machines");
    operation = type;
    failure = "";
    form.reset();
    asked = request;
    writeKey = "";
    adding = type === "room_agent_add" && !source;
    reuse.reset();
    const choosing = type === "room_agent_add" || !!request, updating = type === "room_agent_update";
    // Keep the initial session filter stable while reports and tabs change.
    tabSession = choosing || updating ? firstTabSession(formRoom()) : null;
    target = agent;
    shownTitle = formRoom()?.title;
    shownStatus = formRoom() && statusOf(formRoom());
    permission = agent?.permission;
    const destructive = type === "room_agent_remove" || type === "room_delete", life = CONFIRM[type];
    const changing = type === "room_agent_permission", write = permission !== "workspace-write", confirming = destructive || life || changing;
    const label = { room_agent_remove: "Remove agent", room_delete: "Delete room", room_agent_add: "Add agent", room_agent_request_approve: "Approve and add",
      appearance: "Save appearance", room_agent_update: "Save", room_create: "Create room" }[type] || life?.[1]
      || (changing ? write ? "Allow edits" : "Make read only" : "Rename room");
    el("modal-heading").textContent = destructive
      ? (agent ? "Remove @" + agent.name + " from “" : "Delete “") + shownTitle + "”?"
      : life ? life[0] + " “" + shownTitle + "”?"
      : changing ? write ? "Let @" + agent.name + " edit files?" : "Return @" + agent.name + " to planning?"
      : type === "appearance" ? "Icon and color for @" + agent.name
      : updating ? "Edit @" + agent.name : request ? "Review an agent request" : source ? "Duplicate @" + source.name : label;
    const note = el("room-consequences");
    note.hidden = !confirming;
    note.textContent = life ? life[2] : changing ? (write
      ? "It can now only read. After this it can change files in project " + agent.project + " on " + agent.machine + "."
      : "It can now change files. After this it can only read project " + agent.project + " on " + agent.machine + ".")
      + " This applies from your next message. Nothing is sent now." : agent
      ? "Messages keep their original author. The agent name can be reused. Processes, files and terminals stay untouched."
      : "This permanently deletes the room, its agents and all its messages from Tether. Processes, files and terminals stay untouched.";
    if (destructive && (agent?.zellij_session || (!agent && formRoom()?.agents.some(a => a.zellij_session)))) {
      note.textContent = agent ? "Removes this agent and retires its progress tab. Earlier messages keep their author."
        : "Permanently deletes this room, its messages and agents, and retires their dedicated progress tabs.";
    }
    // Rooms can share a title. The id tells them apart.
    const twin = !!formRoom() && !!roomTag(formRoom(), rooms);
    if (confirming && twin) note.textContent += " Room ID: " + subject + ".";
    if (type === "room_agent_remove" && linkedSession(formRoom(), agent)) note.textContent += " This also revokes its chat access.";
    if (type === "room_rename" && twin) {
      note.hidden = false;
      note.textContent = "Another room has this title. This one is room ID " + subject + ".";
    }
    el("room-submit").className = destructive ? "danger" : "primary";
    el("room-submit").textContent = label;
    el("title-field").hidden = fields.title.disabled = choosing || updating || type === "appearance" || !!confirming;
    if (type === "appearance") chooser.open("appearance", agent);
    if (type === "room_rename") fields.title.value = formRoom().title;
    if (choosing || updating || type === "room_create") {
      chooser.open(choosing ? "add" : updating ? "edit" : "create", agent || source);
      if (adding) agentDefaults();
      if (request) chooser.prefer(formRoom().machine || tabSession?.machine, formRoom().project);
      if (type === "room_create") setup.open(session);
      if (adding) {
        setup.add(session, tabSession);
        if (session && supportsTabs()) fields.agent_kind.value = "live";
        else if (!available().length) fields.agent_kind.value = setup.catalog.supported() ? "attach" : "live";
      }
      if (request) {
        const by = formRoom().members.find(m => m.id === request.member_id)?.name || "A session";
        el("ask-text").textContent = by + " suggests " + request.name + ", using " + providerName(request.provider) + ".";
        el("ask-reason").textContent = request.reason;
        el("ask-note").textContent = "This is only what the session wrote. Choose the settings yourself. Approving adds the agent and starts nothing.";
      }
    }
    layout();
    modal.showModal();
    form.scrollTop = modal.scrollTop = 0;
    feedback();
    if ((type === "room_create" || adding) && setup.catalog.on()) return setup.catalog.focus();
    if (session || addingTab()) return setup.focusTab();
    if (type === "appearance") return el("icon-tiles").querySelector(":checked")?.focus({ preventScroll: true });
    (confirming ? el("room-cancel") : choosing ? fields.machine : updating ? fields.role : fields.title).focus();
  }
  form.onsubmit = event => {
    event.preventDefault();
    if (!modal.open || el("room-submit").hidden || el("room-submit").disabled) return;
    const say = text => { el("form-error").textContent = text; };
    const at = { room_id: subject };
    if (LIFE.has(operation)) return request(operation, at);
    if (operation === "room_agent_permission") {
      return request(operation, { ...at, agent_id: target.id, expected_permission: permission,
        permission: permission === "workspace-write" ? "read-only" : "workspace-write", confirmed: true });
    }
    if (operation === "appearance") {
      const changes = chooser.appearanceChanges();
      if (!Object.keys(changes).length) return modal.close();
      return target.sessionMember
        ? request("room_member_update", { ...at, member_id: target.id, ...changes })
        : request("room_agent_update", { ...at, agent_id: target.id, ...changes });
    }
    if (operation === "room_agent_remove") return request(operation, { ...at, agent_id: target.id });
    if (operation === "room_agent_update") {
      const changes = chooser.changes();
      return changes ? request(operation, { ...at, agent_id: target.id, ...changes }) : modal.close();
    }
    const title = fields.title.value.trim();
    if (operation !== "room_agent_add" && !approving() && !title) return say("Enter a room title.");
    if (operation === "room_rename") return request(operation, { title, ...at });
    if (operation === "room_create" && !setup.last()) {
      const missing = (setup.choosing() && chooser.nameProblem()) || setup.next();
      return missing && say(missing);
    }
    if (withAgent() && chooser.nameProblem()) return say(chooser.nameProblem());
    if (operation === "room_create" || addingSession()) {
      if (setup.problem()) return say(setup.problem());
      if (addingSession() && setup.catalog.savedRoom()?.room_id !== subject) return;
      return request(setup.catalog.savedRoom() ? "room_session_invite" : operation, setup.body());
    }
    if (addingTab()) return request(operation, { ...at, ...setup.member() });
    const agent = chooser.agent();
    if (approving()) {
      if (writeProblem()) return;
      return request(operation, { ...at, agent_request_id: asked.id, agent });
    }
    request(operation, { ...agent, ...at });
  };
  el("room-cancel").onclick = () => modal.close();
  el("ask-use").onclick = () => {
    const missing = chooser.suggest(asked.name, asked.provider);
    el("ask-note").textContent = missing ? "Name filled in. " + missing + " Choose another machine or agent." : "Name and agent filled in. Check them and choose the rest.";
  };
  el("setup-machine").onclick = () => {
    modal.close();
    navigate("machines");
  };
  el("new-room").onclick = () => edit("room_create");
  el("delete-room").onclick = () => edit("room_delete");
  el("rename-room").onclick = () => edit("room_rename");
  el("add-agent").onclick = () => edit("room_agent_add");
  el("use-running-session").onclick = () => {
    if (!adding || !setup.catalog.supported()) return;
    form.querySelector('[name=agent_kind][value=attach]').click();
    setup.catalog.focus();
  };
  el("toggle-agents").onclick = e => {
    const b = e.currentTarget;
    const open = b.getAttribute("aria-expanded") !== "true";
    b.setAttribute("aria-expanded", String(open));
    aside();
    bar.push(open ? { room: selected, panel: "agents" } : dock.target() || { room: selected });
    locate();
  };
  linkTo(el("input-shortcut"), { view: "input" }, () => navigate("input"));
  for (const id of ["connect-from-rooms", "connect-machine"]) {
    el(id).onclick = () => {
      navigate("machines");
      terms.setup();
    };
  }

  function displayIssue(a) {
    if (!a?.zellij_session) return "";
    if (a.tab_error) return a.tab_error + " Use Retry tab in Agents.";
    return a.tab ? "" : "Creating the progress tab in " + a.zellij_session + "…";
  }
  function status(a) {
    if (a.sessionMember) return memberState(room(), a) || "joined";
    if (a.kind === "terminal") return online() && dock.listed(agentTab(a, false)) ? "idle" : "offline";
    if (online() && a.state === "unconfirmed") return a.state;
    if (!online() || agentProblem(a, machines)) return "offline";
    if (a.state === "idle" && displayIssue(a)) return a.tab_error ? "unavailable" : "connecting";
    if (a.paused && ["idle", "error", "offline"].includes(a.state)) return "paused";
    return a.state === "offline" ? "error" : a.state;
  }
  function stateLabel(state, member) {
    if (member && memberLabels[state]) return memberLabels[state];
    if (state === "connecting") return "Setting up";
    if (state === "joined") return "Joined";
    if (state === "idle") return "Ready";
    if (state === "working" || state === "waiting") return "Working";
    if (state === "question") return "Needs input";
    if (state === "paused") return "Paused";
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
    if (a.sessionMember) return a.state === "joined" && supports("room_member_message");
    const ready = ["idle", "error", "question"];
    // A busy agent takes a follow-up only on a server that can queue it.
    if (supports("room_queue")) ready.push("working", "waiting");
    return a.kind !== "terminal" && !displayIssue(a) && !a.paused && ready.includes(status(a));
  }
  // A note only goes into the room. Its own button is the only way to add one.
  const noteText = () => quotes.add(draft.value.trim());
  function noteTools(solo) {
    const on = supports("room_note"), text = draft.value.trim(), files = tray.count();
    // A form with files sends each line break as two characters.
    const over = noteText().replace(/\n/g, files ? "\r\n" : "\n").length - 32768;
    el("note-actions").hidden = !on;
    el("add-note").textContent = files ? "Add note with " + countText(files) : "Add note";
    el("add-note").disabled = locked() || (!text && !files) || over > 0 || tray.settling() || !!tray.problem();
    el("add-note").classList.toggle("primary", solo);
    el("note-hint").hidden = !on || (!solo && !text && !files);
    el("note-hint").textContent = (solo ? "A note stays in this room and starts nothing." : "Add note keeps this in the room without asking an agent.")
      + " Later messages to an agent can include recent notes as untrusted background.";
    sendTo.hidden = el("room-send").hidden = solo;
    const hasSessions = !solo && recipients(room()).some(a => a.sessionMember);
    draft.placeholder = solo ? "Write a note" : hasSessions ? "Write a message, or type @ to choose" : "Message an agent, or type @ to pick one";
    draft.setAttribute("aria-label", solo ? "Write a note" : hasSessions ? "Message an agent or session" : "Message agent");
    return over;
  }
  function compose(edited = false) {
    grow();
    const agents = recipients(room()), over = noteTools(!agents.length);
    if (!agents.length) {
      displayRecipients([]);
      offerNow([]);
      quotes.render([], true);
      el("room-send").disabled = true;
      el("draft-note").textContent = !online() ? "Offline. Draft kept in this tab." : over > 0 ? "Too long to add by " + over + " characters." : tray.problem();
      return;
    }
    return routed(agents, edited, over);
  }
  // A held queue gets its own Send now, and a way straight to the backlog.
  // Returns the held agents among the chosen ones.
  function offerNow(to) {
    const held = to.filter(a => !a.sessionMember && heldOf(a));
    const button = el("room-send-now");
    button.hidden = !held.length || !supports("room_send_now");
    button.disabled = true;
    button.classList.remove("primary");
    el("room-send").classList.add("primary");
    el("room-send").textContent = button.hidden ? "Send ↑" : "Add to queue";
    const review = el("held-review");
    review.hidden = !held.length;
    const key = JSON.stringify(held.map(a => [a.id, a.name, heldOf(a)]));
    if (review.dataset.key === key) return held;
    review.dataset.key = key;
    review.replaceChildren(...held.map(a => {
      const open = node("button", "Review @" + a.name + "'s " + plural(heldOf(a), "held message"));
      open.type = "button";
      open.onclick = () => reviewQueue(a.id);
      return open;
    }));
    return held;
  }
  function reviewQueue(id) {
    showPerson(selected, "agent", id);
    const card = [...el("agents").querySelectorAll(".agent-card")].find(c => c.dataset.agent === id);
    const queue = card?.querySelector(".agent-queue");
    queue?.scrollIntoView({ block: "nearest" });
    // The heading, so a stray key press never removes or runs anything.
    queue?.querySelector("h5")?.focus({ preventScroll: true });
  }
  function displayRecipients(to) {
    const many = to.length > 1, one = many ? null : to[0];
    accent(sendTo, one);
    sendTo.textContent = many ? "Change" : one ? "To @" + one.name : "Choose recipient";
    sendTo.title = many ? "Replace these recipients with one" : one ? "Change recipient" : "Choose who gets this draft";
    for (const chip of chips.children) chip.setAttribute("aria-pressed", String(to.some(a => a.id === chip.dataset.agent)));
    chips.hidden = many || chips.childElementCount < 2;
    chosen.hidden = !many;
    // Keep the same buttons while typing or receiving unrelated room updates.
    const key = many ? JSON.stringify(to.map(a => [a.id, a.name, tone(a)])) : "";
    if (chosen.dataset.key === key) return;
    chosen.dataset.key = key;
    chosen.replaceChildren();
    if (!many) return;
    chosen.append(node("span", "To"));
    for (const a of to) {
      const remove = button("@" + a.name, () => {
        if (!remove.isConnected) return;
        const { names, body } = addressPrefix(draft.value);
        const keep = names.filter(n => n.slice(1).toLowerCase() !== a.name.toLowerCase());
        if (names.length) draft.value = keep.join(" ") + " " + body;
        remember(to.filter(item => item.id !== a.id).map(item => item.id));
        compose();
        draft.focus();
      });
      remove.dataset.agent = a.id;
      remove.setAttribute("aria-label", "Remove @" + a.name);
      remove.title = "Remove @" + a.name;
      remove.append(node("span", "×"));
      accent(remove, a);
      chosen.append(remove);
    }
  }
  // Files only go into a note. Sending the text alone to an agent while files
  // wait here would look as if the agent got them too.
  function withFiles(over, to) {
    quotes.render([], true);
    displayRecipients(to);
    offerNow([]);
    el("room-send").disabled = true;
    el("draft-note").textContent = !online() ? "Offline. Draft and files kept in this tab." : over > 0 ? "Too long to add by " + over + " characters."
      : tray.problem() || "No agent gets files. Choose Add note, or remove the files to send a message" + (to.length ? " to " + to.map(a => "@" + a.name).join(", ") : "") + ".";
  }
  function unknownReason(name) {
    const matches = a => a.name.toLowerCase() === name.slice(1).toLowerCase();
    const session = room().members?.find(matches);
    if (session?.state === "joined") return name + " is an invited session. Update Tether to message it or add a note instead.";
    if (expired(session)) return "The invitation for " + name + " expired. Choose Join again or another recipient.";
    if (session?.attachment) return "Waiting for " + name + " to join chat. Check Join status or choose another recipient.";
    if (session?.terminal_agent_id) return name + " has not joined yet. Open Join room in Agents.";
    if (session) return name + " is an invited session. Wait for it to join or choose another recipient.";
    if (room().agents.some(a => a.kind === "terminal" && matches(a))) return name + " is a terminal. Use Join room for chat or turn typing on in the terminal.";
    return name === "@" ? "Choose a name after @." : "Unknown recipient " + name + ". Check the spelling or choose a different recipient.";
  }
  function blockedReason(a) {
    const state = status(a), name = "@" + a.name;
    if (a.paused) return name + " is paused. Resume it in Agents or change recipients.";
    if (state === "working" || state === "waiting") return name + " is working. Wait for it to finish or change recipients.";
    if (state === "unconfirmed") return name + " has unconfirmed delivery. Check the project before sending again.";
    return name + ": " + (displayIssue(a) || unavailableReason(a, state)) + " You can also change recipients.";
  }
  function routed(agents, edited, noteOver) {
    const current = selection(agents), ids = saved().to, waiting = invited(room(), ids?.[0]);
    const { to, unknown, text } = directed(agents, current, draft.value);
    // Bind names only as the owner edits the draft. A snapshot cannot silently
    // substitute another ID, even if the old name appears again.
    const orphan = ids && !current.length && !waiting && !!draft.value.trim();
    const next = to.map(a => a.id);
    const changed = !same(current.map(a => a.id), next);
    const stale = orphan || (!edited && changed && !unknown);
    if (edited && !orphan && changed && to.length) remember(next);
    const shown = stale ? [] : to;
    if (tray.count()) return withFiles(noteOver, shown);
    quotes.render(shown);
    displayRecipients(shown);
    const many = to.length > 1, first = to[0], blocked = to.find(a => !pickable(a));
    const prefix = many || first?.sessionMember ? to.reduce((n, a) => n + a.name.length + 2, 0) : 0;
    const over = quotes.add(text).length + prefix - 32768;
    const error = !online() ? "Offline. Draft kept in this tab."
      : stale ? ids?.length === 0 ? "Written before this room had an agent. Choose one to send it, or add it as a note."
        : "Recipient removed or changed. Choose who gets this draft again."
      : unknown ? unknownReason(unknown)
      : !first && waiting ? unknownReason("@" + waiting.name)
      : !first ? "Choose a recipient."
      : many && !supports("room_send_many") ? "This server cannot send to multiple recipients. Update Tether or choose one recipient."
      : blocked && text ? blockedReason(blocked)
      : over > 0 ? "Too long to send by " + over + " characters." : "";
    const queues = supports("room_queue");
    const full = queues && to.some(a => !a.sessionMember && fullOf(a));
    el("room-send").disabled = locked() || !isOpen(room()) || !text || !!error || full;
    const held = offerNow(shown);
    // Send now starts for every chosen agent, or for none.
    const problem = !supports("room_send_now") ? null
      : to.filter(a => !a.sessionMember).map(a => nowProblem(a, status(a))).find(Boolean) || "";
    const now = el("room-send-now");
    now.disabled = now.hidden || locked() || !isOpen(room()) || !text || !!error || problem !== "";
    // A full held queue takes nothing more, whatever the draft, so Add to queue
    // stays away and the buttons do not move while typing or sending.
    const closed = !now.hidden && to.some(a => heldOf(a) && fullOf(a));
    el("room-send").hidden = closed;
    // Beside a held queue, starting the new message is the main action.
    now.classList.toggle("primary", closed || !now.disabled);
    el("room-send").classList.toggle("primary", now.disabled);
    const queued = queues && (text || (held.length && !draft.value.trim())) ? queueHint(to, problem) : "";
    const backlog = error && blocked && heldOf(blocked) ? " Its " + plural(heldOf(blocked), "held message") + " stay queued." : "";
    el("draft-note").textContent = (error && error + backlog) || (!text && draft.value.trim() ? "Write a message."
      : queued ? queued
      : !many && first?.sessionMember ? "Posts @" + first.name + " in this room. " + openWait(room(), first, online()).text
        + (memberState(room(), first) ? "" : " The session must read or wait to reply.") : "");
    return { to, text };
  }
  // Choosing one recipient replaces the complete address, keeping the body.
  function address(id) {
    if (dock.shown() || bar.current?.panel === "agents" || bar.current?.agent) {
      dock.leave();
      bar.push({ room: selected });
      locate();
    }
    draft.value = addressPrefix(draft.value).body;
    remember([id]);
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
    const agents = recipients(room());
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
      accent(row, a);
      row.append(a.sessionMember ? sessionMark(a) : portrait(a), node("strong", "@" + a.name), node("span", stateLabel(state, a.sessionMember), "state " + state));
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
    compose(true);
    save();
  }
  list.onmousedown = e => e.preventDefault();
  sendTo.onmousedown = e => { if (menu) e.preventDefault(); };
  sendTo.onclick = () => {
    if (menu?.mode === "address") return closeMenu();
    openMenu("address");
    draft.focus();
  };
  draft.oninput = () => {
    compose(true);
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
    // Without an agent there is nothing to send to, so Enter is a new line.
    if (e.key === "Enter" && !e.shiftKey && recipients(room()).length && !matchMedia("(pointer: coarse)").matches) {
      e.preventDefault();
      // Enter follows the primary button.
      if (el("room-send-now").classList.contains("primary")) el("room-send-now").click();
      else el("room-compose").requestSubmit();
    }
  };
  el("room-compose").onsubmit = e => {
    e.preventDefault();
    post("room-send");
  };
  el("room-send-now").onclick = () => post("room-send-now", { send_now: true });
  function post(control, mode) {
    const result = compose();
    if (el(control).disabled) return;
    // Only the person's own draft is read for a recipient. A quote is added after.
    const { to, text } = result, ids = to.map(a => a.id);
    remember(ids);
    const data = { room_id: selected, text: quotes.add(text), ...mode };
    const after = new Map(to.filter(a => a.sessionMember).map(a => [a.id, lastAddressed(room(), a.id)]));
    const extra = { quote: quotes.current(), after, to };
    if (ids.length > 1) request("room_send_many", { ...data, recipient_ids: ids }, extra);
    else if (to[0].sessionMember) request("room_member_message", { ...data, member_id: ids[0] }, extra);
    else request("room_send", { ...data, agent_id: ids[0] }, extra);
  }
  el("add-note").onclick = () => {
    compose();
    if (el("add-note").disabled || !isOpen(room())) return;
    if (tray.count()) return tray.post(noteText(), { raw: draft.value, quote: quotes.current() });
    request("room_note", { room_id: selected, text: noteText() }, { quote: quotes.current() });
  };
  function drawChips(r) {
    const agents = recipients(r);
    chips.hidden = agents.length < 2;
    chips.replaceChildren(...agents.map(a => {
      const state = status(a);
      const chip = button("@" + a.name, () => address(a.id), "chip");
      accent(chip, a);
      chip.dataset.agent = a.id;
      const blocked = !pickable(a);
      if (blocked) chip.classList.add("busy");
      if (blocked || (a.sessionMember && state !== "joined")) chip.append(node("small", stateLabel(state, a.sessionMember)));
      return chip;
    }));
  }

  function claudeSignIn(a, state) {
    if (a.provider !== "claude" || a.state !== "error" ||
        a.error !== "Sign in to Claude Code on the agent machine and retry.") return null;
    const ssh = machines.find(m => m.name === a.machine)?.transport === "ssh";
    const account = ssh ? "the remote SSH account" : "the user who runs tether-term";
    const help = node("div", null, "agent-reason");
    help.append(node("strong", "Check Claude Code sign-in", "agent-error"),
      node("div", `Open a terminal on ${a.machine} as ${account}.`));
    if (a.claude_profile) help.append(`Run these inside the configuration directory for profile “${a.claude_profile}”.`);
    // Reuse the fixed setup examples. Only the connector knows the profile path.
    const setup = el(a.claude_profile ? "profile-help" : "agent-tools");
    help.append(setup.querySelector(".claude-auth").cloneNode(true));
    if (state === "error" && isOpen(room())) help.append("Then send your message again.");
    return help;
  }

  const opened = new Set(), extras = new Set(); // agent details and More left open
  // An ordinary click is an explicit terminal choice. Copying or opening the
  // address in another tab only shows a preview in that browser.
  function terminalChoice(t, label, open, disabled, cls, roomId = selected) {
    if (!disabled && (t.progress || t.tab) && isUuid(roomId) && isUuid(t.agent)) {
      const link = linkTo(node("a", label, cls), tabTarget(roomId, t), () => {
        if (link.isConnected) open(t);
      });
      return link;
    }
    const b = button(label, () => open(t), cls);
    b.disabled = disabled;
    return b;
  }
  function editablePortrait(a) {
    const picture = portrait(a);
    if (!isOpen(room()) || !supports(a.sessionMember ? "room_member_update" : "room_agent_appearance")) return picture;
    const change = button("", () => edit("appearance", a), "agent-appearance");
    change.title = "Change icon and color for @" + a.name;
    change.setAttribute("aria-label", change.title);
    change.disabled = locked();
    change.append(picture);
    return change;
  }
  const addQuota = (card, line) => line && card.append(line);
  function agentCard(a) {
    const card = node("article", null, "agent-card");
    accent(card, a);
    const head = node("div", null, "room-row");
    const state = status(a);
    const identity = node("div", null, "identity");
    if (a.kind === "terminal") {
      const t = agentTab(a, false), live = state !== "offline";
      const open = () => dock.open(t);
      const m = linkedSession(room(), a);
      const label = m?.attachment && m.state === "joined" ? "@" + m.name
        : m?.attachment?.status === "failed" && a.name === m.kind && a.tab?.name ? a.tab.name : "@" + a.name;
      const name = button(label, open, "address-agent");
      name.title = "Open terminal for " + label;
      name.disabled = !isOpen(room()) || !live;
      identity.append(name, node("small", [a.tab?.name, a.terminal, a.machine].join(" · ")));
      const activity = memberState(room(), m);
      const profile = { ...a, provider: m?.kind };
      accent(card, profile);
      head.append(editablePortrait(profile), identity,
        node("span", activity ? memberLabels[activity] : live ? "Terminal" : "Unavailable", "state " + (activity || state)));
      card.append(head);
      if (isOpen(room())) addQuota(card, quotaSession(a.machine, m?.state === "joined" ? m.kind : "", m?.id));
      if (!isOpen(room())) {
        if (m) card.append(people.linked(room(), m, a));
        return card;
      }
      const actions = node("div", null, "actions");
      const view = terminalChoice(t, "Open terminal", open, !live, "terminal-link");
      const change = button("Change tab", () => link(a), "attach");
      const remove = button("Remove", () => edit("room_agent_remove", a), "danger remove-agent");
      change.disabled = remove.disabled = locked();
      let about = live ? "Turn typing on in the terminal to talk to this process."
        : "Check the machine and tab, or choose a new tab.";
      if (chat.supported()) {
        const joined = m?.state === "joined";
        const join = button(joined ? "Message @" + m.name : expired(m) && supports("room_session_rejoin") ? "Join again"
          : m?.attachment ? m.join_code ? "Compare code" : "Join status" : "Join room", () => {
          if (join.isConnected) joined ? messageSession(m) : chat.show(a);
        }, joined ? "message-session" : "join-chat");
        join.disabled = locked() || (!joined && !live && !m?.attachment);
        actions.append(join);
        if (joined) about = "Joined as @" + m.name + ". " + openWait(room(), m, online()).text;
        else if (m?.attachment) about = attachmentStatus(m, supports("room_session_rejoin"));
        else if (m) about = expired(m) ? attachmentStatus(m, supports("room_session_rejoin")) : "Pending · @" + m.name + " has not joined chat.";
        else if (live) about = "Join room from the running Codex or Claude Code session. Terminal access stays separate.";
      }
      actions.append(view, change, remove);
      card.append(node("div", about, "agent-reason"), actions);
      if (m) card.append(people.linked(room(), m, a));
      return card;
    }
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
    head.append(editablePortrait(a), identity, pill);
    card.append(head);
    if (isOpen(room())) addQuota(card, quotaBadge(a));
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
    const usage = usageOf(a, room().messages);
    if (usage) details.append(usage);
    card.append(details);
    if (a.paused) card.append(node("div", pausedNote(a, state), "agent-reason"));
    const signIn = claudeSignIn(a, state);
    // A held queue says what happened and what to do, without "send again".
    if (badge === "Unavailable" && !a.tab_error && !a.queue_hold && (!signIn || state !== "error")) card.append(node("div", unavailableReason(a, state), "agent-reason"));
    if (signIn) card.append(signIn);
    else if (a.error) card.append(node("div", a.error, "agent-error"));
    if (!isOpen(room())) return card;
    const actions = node("div", null, "actions");
    if (a.zellij_session) {
      const state = a.tab_error || (a.tab ? a.zellij_session + " / " + a.tab.name + " · View only"
        : "Creating progress tab in " + a.zellij_session);
      card.append(node("div", state, a.tab_error ? "agent-error" : "agent-reason"));
      if (a.tab_error) {
        const retry = button("Retry tab", () => request("room_agent_update",
          { room_id: selected, agent_id: a.id, zellij_session: a.zellij_session }));
        retry.disabled = locked() || a.state !== "idle" || !!queueOf(a).length;
        actions.append(retry);
      }
    }
    if (a.session) {
      actions.append(progressButton(a, tab => dock.open(tab)));
    }
    if (a.terminal && !a.tab_error) {
      const t = agentTab(a, false), exists = dock.listed(t);
      const text = a.tab ? a.tab.name + (exists ? "" : " · Unavailable") : "Choose a tab in " + a.terminal;
      const shortcut = terminalChoice(t, a.zellij_session ? (exists ? "Open terminal" : "Terminal unavailable") : "›_ " + text, dock.open, !online() || (!!a.tab && !exists), "terminal-link");
      shortcut.title = [a.machine, a.terminal, a.tab?.name].filter(Boolean).join(" / ");
      if (a.zellij_session) shortcut.setAttribute("aria-label", shortcut.textContent + " for @" + a.name);
      actions.append(shortcut);
    }
    const attach = button(pinLabel(a), () => link(a), "attach");
    attach.disabled = locked();
    const canCreate = machines.some(m => m.name === a.machine && m.agent_tabs);
    if (supportsTabs() && !a.terminal && !a.zellij_session && !canCreate) actions.append(attach);
    const less = a.terminal && !a.zellij_session ? [attach] : [];
    const start = state === "stopped";
    const control = button(start ? "Start" : "Stop", () => request(start ? "room_agent_start" : "room_agent_stop",
      { room_id: selected, agent_id: a.id }));
    control.disabled = locked() || state === "offline";
    const copy = button("Duplicate", () => edit("room_agent_add", null, a), "duplicate-agent");
    copy.disabled = locked();
    if (chooser.supported()) {
      const change = button("Edit", () => edit("room_agent_update", a), "edit-agent");
      change.disabled = locked() || a.state !== "idle" || !!queueOf(a).length;
      change.title = queueOf(a).length ? "Run or remove its queued messages first"
        : a.state === "idle" ? "Edit agent identity" : "Edit when the agent is ready";
      if (canCreate && !a.terminal && !a.zellij_session) {
        change.textContent = "Add terminal";
        change.title = "Choose a Zellij session for a dedicated progress tab";
        actions.append(change);
      } else less.push(change);
    }
    if (supports("room_agent_permission")) {
      const write = a.permission === "workspace-write";
      const change = button(write ? "Make read only" : "Allow edits", () => edit("room_agent_permission", a), "permission-agent");
      change.disabled = locked() || a.state !== "idle" || a.paused || state === "offline" || !!queueOf(a).length;
      change.title = queueOf(a).length ? "Run or remove its queued messages first"
        : change.disabled ? "Permission can change when the agent is ready and not paused" : "";
      less.push(change);
    }
    const remove = button("Remove", () => edit("room_agent_remove", a), "danger remove-agent");
    remove.disabled = locked() || !!queueOf(a).length;
    if (queueOf(a).length) remove.title = "Run or remove its queued messages first";
    less.push(copy, remove);
    if (queueOf(a).length) card.append(queueList(a, state));
    if (!supports("room_agent_pause")) {
      actions.append(...less, control);
      card.append(actions);
      return card;
    }
    // Everyday controls stay in view. The rest is one tap away.
    if (a.paused || !["stopped", "unconfirmed"].includes(a.state)) {
      const pause = button(a.paused ? "Resume" : "Pause", () => request(a.paused ? "room_agent_resume" : "room_agent_pause",
        { room_id: selected, agent_id: a.id }), "pause-agent");
      pause.disabled = locked();
      pause.setAttribute("aria-label", pause.textContent + " @" + a.name);
      if (!a.paused) pause.title = mustStop(a) ? "Lets the current turn finish, then holds new messages" : "Holds new messages until you resume it";
      actions.append(pause);
    }
    actions.append(control);
    const more = node("details", null, "agent-more"), rest = node("div", null, "actions");
    more.open = extras.has(a.id);
    more.ontoggle = () => more.open ? extras.add(a.id) : extras.delete(a.id);
    rest.append(...less);
    more.append(node("summary", "More"), rest);
    card.append(actions, more);
    return card;
  }
  // Resume continues a waiting queue, so never promise that it sends nothing.
  function pausedNote(a, state) {
    const n = queueOf(a).length, queued = plural(n, "queued message");
    const held = a.queue_hold && !a.queue_away;
    const after = !n ? "" : held ? " The queue stays held until you run it." : " Then its " + queued + " can run.";
    if (["working", "waiting"].includes(state)) return "Pausing. It finishes this turn first." + (n ? " Queued messages wait." : "");
    if (state === "question") return "Paused. Resume it to answer." + after;
    if (!n) return "Paused. Resume it to send messages. Resuming sends nothing.";
    return held ? "Paused. Resuming runs nothing." + after : "Paused. Resuming runs its " + queued + ".";
  }
  function queueList(a, state) {
    const box = node("section", null, "agent-queue"), list = node("ol");
    box.setAttribute("aria-label", "Queued messages for @" + a.name);
    const heading = node("h5", "Queued (" + a.queue.length + ")");
    heading.tabIndex = -1;
    box.append(heading);
    const next = a.queue_away ? " It continues by itself when the agent is ready. You can also run or remove."
      : a.queue_hold === "The last turn failed." ? " Check the project, then run or remove. A successful new message also continues it."
      : " Check the project, then run or remove.";
    if (a.queue_hold) box.append(node("div", "Queue held. " + a.queue_hold + next, "agent-error"));
    a.queue.forEach((e, i) => {
      const item = node("li"), remove = button("Remove", () => request("room_queue_remove",
        { room_id: selected, agent_id: a.id, message_id: e.message_id }), "remove-queued");
      remove.disabled = locked();
      remove.setAttribute("aria-label", "Remove queued message " + (i + 1) + " for @" + a.name);
      item.append(node("span", e.text), remove);
      list.append(item);
    });
    box.append(list);
    if (a.queue_hold) {
      const label = a.queue.length > 1 ? "Run all " + a.queue.length + " in order" : "Run held message";
      const run = button(label, () => request("room_queue_run", { room_id: selected, agent_id: a.id }), "run-queued");
      run.disabled = locked() || a.paused || !["idle", "error"].includes(state);
      run.setAttribute("aria-label", label + " for @" + a.name);
      run.title = !run.disabled ? "" : a.paused ? "Resume the agent first" : state === "question" ? "Reply to its question first" : "The agent must be available. Start it if it is stopped.";
      box.append(run);
    }
    return box;
  }
  // Hold every agent of the room, one confirmed request after another. It stops
  // at the first refusal or lost connection and never resumes anything.
  let holding = null;
  const holdable = a => a.kind !== "terminal" && !a.paused && !["stopped", "unconfirmed"].includes(a.state);
  function holdNext() {
    if (!holding) return;
    const { room: id, ids, total } = holding, r = rooms.find(item => item.id === id);
    let next;
    while (ids.length && !next) {
      const agent = ids.shift();
      next = r?.agents.find(a => a.id === agent && holdable(a));
      if (!next) holding.done++;
    }
    let ok = false;
    if (!next || !request("room_agent_pause", { room_id: id, agent_id: next.id }, {
      before: "Pause all stopped after " + holding.done + " of " + total + ". ",
      done() {
        ok = true;
        if (holding) holding.done++;
      },
      settled() {
        if (ok) queueMicrotask(holdNext);
        else holding = null;
      },
    })) holding = null;
  }
  el("hold-agents").onclick = () => {
    if (locked() || holding) return;
    const ids = room().agents.filter(holdable).map(a => a.id);
    holding = { room: selected, ids, total: ids.length, done: 0 };
    holdNext();
  };
  // The one way into an agent's progress, on its card, while it works and on
  // its question. Always the read only display of the current turn.
  function progressButton(a, open, named, roomId) {
    const tab = agentTab(a, !a.zellij_session);
    const b = terminalChoice(tab, "View progress" + (named ? " of @" + a.name : ""), open,
      !online() || !dock.listed(tab), "view-progress", roomId);
    b.title = b.disabled ? "Waiting for progress on " + a.machine : "Read only progress of @" + a.name + " on " + a.machine;
    b.setAttribute("aria-label", "View progress of @" + a.name + " on " + a.machine);
    return b;
  }
  // One word per agent, so nobody is counted twice. Paused is not stopped.
  function duty(a) {
    const state = status(a);
    return ["working", "waiting"].includes(state) ? "working" : state === "question" ? "question" : a.state === "stopped" ? "stopped"
      : a.paused ? "paused" : state === "offline" ? "offline" : state === "idle" ? "ready" : "check";
  }
  function workload(r) {
    const duties = r.agents.map(a => {
      const member = linkedSession(r, a);
      if (member?.state === "invited") return member.attachment?.status === "failed" ? "failed" : "invited";
      return memberState(r, member) || duty(a);
    });
    return [["working", "working"], ["sending", "sending"], ["sent", "sent"], ["reading", "picked up"], ["waiting", "awaiting reply"],
      ["ready", "ready"], ["invited", "invited"], ["failed", "delivery unconfirmed"], ["paused", "paused"], ["stopped", "stopped"], ["check", "to check"], ["offline", "offline"]]
      .map(([id, label]) => [duties.filter(d => d === id).length, label])
      .concat([false, true].map(held => [r.agents.reduce((n, a) => n + (!!a.queue_hold === held ? queueOf(a).length : 0), 0), held ? "held in queue" : "queued"]))
      .filter(([n]) => n).map(([n, label]) => n + " " + label);
  }
  // Paused and stopped agents take no messages, so they sit in their own group.
  let agentFocus;
  function roster(r) {
    const box = el("agents"), active = document.activeElement;
    if (box.contains(active)) agentFocus = [active.closest(".agent-card")?.dataset.agent, active.textContent];
    else agentFocus = null;
    const card = a => {
      const item = agentCard(a);
      item.dataset.agent = a.id;
      const target = { room: r.id, agent: a.id };
      if (isUuid(r.id) && isUuid(a.id)) {
        item.querySelector(".address-agent").after(itemLink(target, "@" + a.name, () => bar.go(target)));
      }
      return item;
    };
    if (!supports("room_agent_pause")) box.replaceChildren(...r.agents.map(card));
    else {
      const rest = r.agents.filter(a => a.paused || a.state === "stopped"), busy = r.agents.filter(a => !rest.includes(a));
      box.replaceChildren(...[["Active", busy], ["Paused or stopped", rest]].filter(([, list]) => list.length).map(([label, list]) => {
        const group = node("section", null, "agent-group"), head = node("h4", label + " (" + list.length + ")");
        group.setAttribute("aria-label", label);
        group.append(head, ...list.map(card));
        return group;
      }));
    }
    // A redraw must not drop keyboard focus out of the panel.
    if (agentFocus) [...box.querySelectorAll(".agent-card")].find(c => c.dataset.agent === agentFocus[0])
      ?.querySelectorAll("button,summary,a,h5").forEach(b => { if (b.textContent === agentFocus[1]) b.focus({ preventScroll: true }); });
    el("hold-agents").hidden = !isOpen(r) || !supports("room_agent_pause") || r.agents.filter(holdable).length < 2;
    el("hold-agents").disabled = locked();
    const waits = r.agents.filter(a => duty(a) === "question"), summary = el("agent-summary"), parts = workload(r);
    const key = JSON.stringify([waits.map(a => a.id), parts]);
    summary.hidden = !r.agents.length;
    if (summary.dataset.key === key) return;
    summary.dataset.key = key;
    summary.replaceChildren(...(waits.length ? [button(waits.length + (waits.length === 1 ? " needs input" : " need input"),
      () => showQuestion(waiting(room())[0]))] : []), node("span", parts.join(" · ")));
  }

  function empty(target, title, hint, label, click, more) {
    const box = node("div", null, "room-intro");
    box.append(node("div", "#", "room-mark"), node("h2", title), node("p", hint));
    if (click) {
      const action = button(label, click, "primary");
      action.disabled = locked();
      box.append(action);
    }
    if (more) {
      const other = button("Invite a session", more, "intro-invite");
      other.disabled = locked();
      box.append(other);
    }
    target.replaceChildren(box);
  }
  function introduce(r) {
    const invited = r.members?.findLast(m => m.attachment && m.state === "invited");
    if (!isOpen(r)) empty(history, "No messages", "This room is " + statusOf(r) + ". Nothing was written in it.");
    else if (invited && !recipients(r).length) empty(history, "Waiting for a session",
      attachmentStatus(invited, supports("room_session_rejoin")),
      invited.join_code ? "Compare code" : expired(invited) && supports("room_session_rejoin") ? "Join again" : "Join status", () => chat.attachment(invited));
    else if (recipients(r).length && !chatAgents(r).length) empty(history, "Message a joined session",
      "Send a mention in this room. The session must read or wait for messages to reply.");
    else if (chat.supported() && r.agents.length && !chatAgents(r).length) {
      const a = r.agents[0], m = linkedSession(r, a);
      const verified = setup.catalog.forTab(agentTab(a, false));
      empty(history, m ? "Waiting for a session" : "Join room from your session",
        verified && !m ? "Review the running session and invite it to this room without typing into its terminal."
          : "Paste a prompt into the running Codex or Claude Code session. Chat never types into the terminal.",
        r.agents.length === 1 ? "Join room" : "Choose a session", () => r.agents.length === 1 ? chat.show(a) : revealPeople());
    }
    else if (r.agents.length && !chatAgents(r).length) empty(history, "Terminal agents",
      "Open a terminal and turn typing on to interact with the running process. Room notes stay here.",
      r.agents.length === 1 ? "Open @" + r.agents[0].name : "Choose an agent", () => dock.open());
    else if (r.agents.length && r.brief) empty(history, "Ready when you are", "Put the saved " + (r.purpose === "research" ? "question" : "brief")
      + " in the message box, check it and send it yourself.", "Use it in a message", () => openWork("brief-agent"));
    else if (r.agents.length) empty(history, "Start a conversation", supports("room_send_many") && recipients(r).length > 1
      ? "Start with one or more @names, then write your message." : "Type @ to pick an agent, then write your message.");
    else if (canAdd()) empty(history, "Add your first agent", (setup.catalog.supported() ? "Invite a running session to chat or set up a new chat agent."
      : supportsTabs() ? "Choose a live terminal tab or set up a chat agent." : "Choose a machine, project and provider. Agents start when you message them.") + noteToo(),
      "Add agent", el("add-agent").onclick, inviteToo(r));
    else empty(history, "Connect an agent", (machines.length === 1
      ? machines[0].name + " is connected but not ready for agents. " + machineReason(machines[0])
      : machines.length ? "None of the connected machines is ready for agents. Machines shows what each one needs."
      : "Connect a machine with an allowed project and Codex or Claude Code, then come back to add an agent.") + noteToo(),
      "Open Machines", () => navigate("machines"), inviteToo(r));
  }
  const noteToo = () => supports("room_note") ? " You can also write a note below." : "";
  const inviteToo = r => people.canInvite(r) ? () => people.invite() : null;
  const talkable = r => isOpen(r) && (recipients(r).length > 0 || supports("room_note"));
  function messageSession(m) {
    if (!isOpen(room()) || !recipients(room()).some(a => a.sessionMember && a.id === m.id)) return;
    el("toggle-agents").setAttribute("aria-expanded", "false");
    address(m.id);
  }
  const memberContext = {
    rooms: () => rooms, room, supports, online, locked, isOpen, when, request, notice, message: messageSession,
    memberState, memberLabels,
    waiting: type => pending?.type === type ? pending : null,
    retry: () => { if (pending?.uncertain && online()) transmit(); },
    dismiss: () => finish(),
  };
  const chat = createSessionChat({
    ...memberContext, settings: () => chatSettings, live: a => dock.listed(agentTab(a, false)),
    conversation: (a, m) => a ? setup.catalog.forTab(agentTab(a, false)) : setup.catalog.byId(m.attachment?.id),
    review(a) {
      const conversation = setup.catalog.forTab(agentTab(a, false));
      if (!conversation) return false;
      const existing = { room_id: selected, agent_id: a.id, title: room().title };
      edit("room_create", null, null, { conversation, existing });
      return true;
    },
    provider(a) {
      const session = machines.find(m => m.name === a.machine)?.sessions.find(s => s.name === a.terminal);
      return session?.tab_providers?.[a.tab.id];
    },
  });
  const people = createMembers({
    ...memberContext, chat, editablePortrait,
    clear() { if (!pending && failure) finish(); },
    review: q => edit("room_agent_request_approve", null, null, null, q),
    reveal() {
      revealPeople();
      bar.push({ room: selected, panel: "agents" });
    },
    open: target => visit(target, true), showAgent: (id, agent) => showPerson(id, "agent", agent),
  });
  // Bring the panel with sessions and agents into view.
  function revealPeople() {
    if (dock.shown()) dock.leave();
    aside();
    // On a wide page the panel is already there. Opening it over the room
    // would cover the message box without a button to close it.
    if (!el("roster").getClientRects().length) el("toggle-agents").setAttribute("aria-expanded", "true");
  }

  // ---------- the menu of a room ----------
  const plural = (n, what) => n + " " + what + (n === 1 ? "" : "s");
  const requestsOf = r => isOpen(r) ? r.agent_requests || [] : [];
  // Sessions are counted apart. Joined only means the invitation was used.
  function summary(r) {
    const members = r.members || [], joined = members.filter(m => m.state === "joined").length, last = r.messages.at(-1);
    const asks = r.agents.filter(a => duty(a) === "question"), requests = requestsOf(r);
    const known = online() && isOpen(r);
    const agents = !r.agents.length ? "No agents" : plural(r.agents.length, "agent")
      + (known ? ": " + [...(asks.length ? [asks.length + (asks.length === 1 ? " needs" : " need") + " input"] : []), ...workload(r)].join(", ") : "");
    const from = m => members.find(o => o.id === m)?.name || "A session";
    const idle = kind => r.agents.filter(a => duty(a) === kind).map(a => ({ kind, id: a.id, name: "@" + a.name }));
    return {
      title: r.title,
      state: [{ open: "Open", closed: "Closed", archived: "Archived" }[statusOf(r)], roomTag(r, rooms), !online() && "Offline, last known state"].filter(Boolean).join(" · "),
      lines: [last ? when(last.at) + " · " + last.author + ": " + excerpt(last.text || "Files", 70) : "No messages", agents,
        ...(members.length ? [plural(members.length, "invited session") + ": " + [joined && joined + " joined", members.length - joined && (members.length - joined) + " not joined yet"].filter(Boolean).join(", ")] : [])],
      people: !known ? [] : [...idle("question"), ...requests.map(q => ({ kind: "request", id: q.id, name: from(q.member_id) + " suggests " + q.name })),
        ...["check", "paused", "stopped", "offline"].flatMap(idle),
        ...members.filter(m => m.state !== "joined").map(m => ({ kind: "invited", id: m.id, name: m.name }))],
      total: r.agents.length + members.length + requests.length,
    };
  }
  // The open room keeps its place and draft. Another one is opened as usual.
  function enter(id) {
    if (id === selected && view === "rooms") showView("rooms");
    else select(id, undefined, true);
    return room()?.id === id;
  }
  function showPerson(id, kind, who) {
    if (!enter(id)) return;
    const agent = room().agents.find(a => a.id === who);
    if (kind === "question" && agent) {
      if (matchMedia("(max-width: 1100px)").matches) aside();
      return showQuestion(agent);
    }
    revealPeople();
    const field = kind === "request" ? "request" : kind === "invited" ? "member" : "agent";
    bar.push(who ? { room: id, [field]: who } : { room: id, panel: "agents" });
    locate();
    if (kind === "request" || kind === "invited") return people.show(who);
    const card = [...el("agents").querySelectorAll(".agent-card")].find(c => !agent || c.dataset.agent === who);
    card?.scrollIntoView({ block: "nearest" });
    (card?.querySelector(".address-agent") || el("roster").querySelector("button:enabled"))?.focus({ preventScroll: true });
  }
  const roomMenu = createRoomMenu({
    room: id => rooms.find(r => r.id === id), summary, locked,
    actions: r => roomActions(r, supports),
    go: showPerson,
    details(id) {
      if (!enter(id)) return;
      if (dock.shown()) dock.leave();
      openWork();
    },
    edit: (type, id) => edit(type, null, null, null, null, id),
  });
  roomMenu.trigger(el("room-more"), () => selected);
  const cards = createFileCards({ room, rooms: () => rooms, supports, online, isOpen, token, when, refresh, notice });
  const tray = createTray({
    room, supports, online, locked, isOpen, token, refresh, view: cards.view, unview: cards.unview,
    changed: () => render(),
    sent(id, { raw, quote }, message) {
      written(id, raw, quote);
      if (!rooms.find(r => r.id === id)?.messages.some(m => m.id === message)) refresh();
      render();
    },
  });
  const talk = createConversation({
    files: cards,
    rooms: () => rooms, fresh: news, watching,
    canReply: r => talkable(r),
    reply(m) {
      if (talkable(room())) quotes.start(m);
    },
    canInvite: r => people.canInvite(r),
    invite: m => people.invite(m.id),
    picked: () => reply.picked(), usable: m => reply.usable(m), collect: m => reply.toggle(m.id),
    open: target => visit(target, true),
    caught() {
      markRead(room());
      roomList(room());
    },
  });
  const quotes = createQuotes({
    room, open: target => visit(target, true),
    changed: () => compose(),
    focus: () => draft.focus({ preventScroll: true }),
  });
  const reply = createReply({
    room, online, notice, rooms: () => rooms, open: target => visit(target, true), changed: () => talk.picks(),
    opening() {
      work.close(false);
      el("toggle-agents").setAttribute("aria-expanded", "false");
    },
  });
  // Make room for the conversation, a terminal or another panel.
  function aside() {
    work.close(false);
    reply.close(false);
  }
  // Rebuild from the current snapshots so reloads and other browsers agree.
  // The only local states bridge Send to its receipt and the next snapshot.
  const activeMembers = new Map();
  let activityTimer, receipt, activityKey;
  function memberState(r, m) {
    return m && activeMembers.get(r.id)?.get(m.id)?.state;
  }
  function updateActivity() {
    clearTimeout(activityTimer);
    activeMembers.clear();
    if (!online() || !supports("room_member_message")) return;
    const now = Date.now();
    let next = Infinity;
    const sending = pending?.after?.size && !pending.uncertain && pending.payload;
    for (const r of rooms) {
      if (!isOpen(r) || !r.members?.length) continue;
      const active = memberActivity(r, machines, now);
      const posting = sending?.room_id === r.id;
      const after = posting ? pending.after : receipt?.room_id === r.id && now < receipt.until ? receipt.after : null;
      if (after) {
        for (const m of r.members) {
          if (m.state !== "joined" || !after.has(m.id) || after.get(m.id) !== lastAddressed(r, m.id)) continue;
          active.set(m.id, { name: m.name, state: posting ? "sending" : "sent", until: posting ? Infinity : receipt.until });
        }
      }
      if (active.size) activeMembers.set(r.id, active);
      for (const item of active.values()) if (item.until < next) next = item.until;
    }
    // An idle room may receive no more frames before a status expires.
    if (next < Infinity) activityTimer = setTimeout(render, Math.max(1, next - Date.now()));
  }
  function activityItem(state, name, before, after) {
    const item = node("span", null, "activity-item"), wave = node("span", null, "activity-wave");
    item.dataset.state = wave.dataset.state = state;
    wave.setAttribute("aria-hidden", "true");
    wave.append(node("i"), node("i"), node("i"), node("i"), node("i"));
    const text = node("span", null, "activity-text");
    text.append(before, node("strong", name), after);
    item.append(wave, text);
    return item;
  }
  function activity(r) {
    const busy = isOpen(r) ? chatAgents(r).filter(a => ["working", "waiting"].includes(status(a))) : [];
    // A newer timestamp with the same visible status must not restart the
    // animation or announce the same message again.
    const sessions = [...(activeMembers.get(r?.id) || [])].map(([id, m]) => [id, m.name, m.state]);
    const box = el("room-activity"), views = busy.filter(a => (a.session || (a.zellij_session && a.tab && !a.tab_error)) && dock.listed(agentTab(a, !a.zellij_session)));
    const key = JSON.stringify([r?.id, sessions, busy.map(a => [a.id, a.name, a.paused]), views.map(a => [a.id, a.session])]);
    if (key === activityKey) return;
    activityKey = key;
    const phrases = {
      sending: ["Sending to ", ""], sent: ["Sent to ", ""], reading: ["", " picked up your message"],
      working: ["", " is working"], waiting: ["Awaiting reply from ", ""], offline: ["Sent to ", " · Machine offline"],
    };
    const items = sessions.map(([, name, state]) => activityItem(state, "@" + name, ...phrases[state]));
    if (busy.length) {
      const names = busy.map(a => "@" + a.name), text = names.length < 3 ? names.join(" and ") : names.length + " agents";
      items.push(activityItem("working", text, "", (names.length === 1 ? " is" : " are") + " working"
        + (busy.every(a => a.paused) ? ", then pausing" : "")));
    }
    box.hidden = !items.length;
    box.replaceChildren(...items, ...views.slice(0, 2).map(a => progressButton(a, tab => dock.open(tab), views.length > 1)));
  }
  const picker = el("terminal-picker"), linkTabs = tabs(el("link-session"));
  let linking, openPin;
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
    if (!isOpen(room())) return picker.close();
    const a = room()?.agents.find(agent => agent.id === linking);
    if (!a) return picker.close();
    linkTabs.refresh();
    el("save-link").disabled = locked() || !linkTabs.value() || !linkTabs.changed();
    el("unlink").hidden = !a.terminal || a.kind === "terminal";
    el("unlink").disabled = locked();
    el("link-note").textContent = !supportsTabs() ? "Update the Tether server to choose a live tab."
      : linkedSession(room(), a) ? "Changing tabs revokes this session’s chat access. The new tab opens view only."
      : openPin ? "Opens view only." : "Messages still go to the chat agent.";
  }
  function pinLabel(a) {
    return a.kind === "terminal" ? "Change tab" : a.terminal ? "Change pin" : "Pin a tab";
  }
  function link(a, fromSession = false) {
    if (locked()) return;
    if (dock.shown()) dock.leave();
    linking = a.id;
    openPin = fromSession || a.kind === "terminal";
    const action = pinLabel(a);
    el("link-heading").textContent = action + " for @" + a.name;
    el("save-link").textContent = openPin ? "Save and open" : "Save";
    const target = a.terminal && { machine: a.machine, session: a.terminal, tab: a.tab };
    const preferred = firstTabSession(room());
    linkTabs.open({ host: a.machine, target, session: preferred?.machine === a.machine ? preferred : null });
    refreshLinks();
    picker.showModal();
    linkTabs.focus();
  }
  function saveLink(pin) {
    if (locked()) return;
    const a = room().agents.find(a => a.id === linking);
    request("room_agent_terminal", { room_id: selected, agent_id: linking, ...pin }, { focus: openPin && pin.tab && a.machine });
    picker.close();
  }
  el("link-form").onchange = refreshLinks;
  el("link-form").onsubmit = e => {
    e.preventDefault();
    if (!el("save-link").disabled && !linkTabs.problem()) saveLink(linkTabs.pin());
  };
  el("unlink").onclick = () => saveLink({ terminal: "" });
  el("cancel-link").onclick = () => picker.close();
  picker.onclose = () => { if (!picker.open) linking = null; };

  // A save receipt and the new state can arrive in either order. A managed
  // agent stays in chat even when it has a terminal shortcut.
  let openSaved;
  function followSaved(awaitingState = false) {
    const t = openSaved;
    if (!t) return;
    openSaved = null;
    if (selected !== t.room || view !== "rooms" || !online() || document.hidden) return;
    const a = room()?.agents.find(a => a.id === t.id);
    if (t.managed) {
      if (!a && awaitingState) openSaved = t;
      if (!a || a.kind === "terminal" || !isOpen(room()) || modal.open) return;
      notice("Added @" + a.name + "." + (a.zellij_session ? " Progress in " + a.zellij_session + "." : a.tab ? " Terminal shortcut: " + a.tab.name + " in " + a.terminal + "." : "")
        + (draft.value.trim() && !saved().to?.includes(a.id) ? " Your draft kept its recipient." : ""));
      const card = [...el("agents").querySelectorAll(".agent-card")].find(c => c.dataset.agent === a.id);
      card?.scrollIntoView({ block: "nearest" });
      const chip = [...chips.children].find(c => c.dataset.agent === a.id);
      chip?.scrollIntoView({ block: "nearest", inline: "nearest" });
      draft.focus({ preventScroll: true });
      return;
    }
    if (!a || (t.kind && a.kind !== t.kind) || a.terminal !== t.terminal || a.machine !== t.machine || !sameTab(a.tab, t.tab)) {
      // Wait only for the broadcast that belongs to this save. A later edit
      // by another browser must never open a terminal here.
      if (awaitingState) openSaved = t;
      return;
    }
    if (t.joinChat) chat.show(a);
    else dock.open(agentTab(a, false));
  }
  const dock = createDock({
    terms, room, online, supports, isOpen, isProgress,
    machines: () => machines,
    viewing: () => view === "rooms",
    choose: a => link(a, true),
    opening(t) {
      openSaved = null;
      aside();
      bar.push(tabTarget(selected, t));
      locate();
      el("toggle-agents").setAttribute("aria-expanded", "false");
    },
  });
  el("return-room").onclick = () => {
    dock.leave();
    bar.push({ room: selected });
    render();
    (el("room-compose").hidden ? el("show-terminals") : draft).focus({ preventScroll: true });
  };

  function render() {
    updateActivity();
    feedback();
    const r = room();
    dock.draw(r);
    tray.render();
    // On reconnect, wait for fresh room and session snapshots before reopening.
    if (dock.attached() && online()) terms.reopen(true);
    attention();
    for (const id of ["new-room", "rename-room", "delete-room", "add-agent"]) el(id).disabled = locked();
    detail(r);
    cards.update();
    people.render();
    chat.render();
    markRead(r);
    roomList(r);
    roomMenu.draw();
    locate();
  }
  // One row per room: the room itself, and its menu.
  const lines = new Map();
  function line(item, current) {
    if (!lines.has(item.id)) {
      const made = node("div", null, "room-line"), more = button("⋯", null, "room-more");
      const b = isUuid(item.id) ? linkTo(node("a"), { room: item.id }, () => select(item.id))
        : button("", () => select(item.id));
      b.dataset.room = more.dataset.more = item.id;
      roomMenu.trigger(more, () => item.id);
      made.append(b, more);
      lines.set(item.id, made);
    }
    const made = lines.get(item.id), [b, more] = made.children, count = unread(item), last = item.messages.at(-1)?.at;
    const working = online() ? item.agents.filter(a => a.state === "working").length
      + [...(activeMembers.get(item.id)?.values() || [])].filter(m => m.state === "working").length : 0;
    const requests = requestsOf(item).length;
    const waits = item.agents.some(a => a.state === "question");
    const label = waits ? "Needs input" : requests ? plural(requests, "request") : working ? working + " working" : "";
    const tag = roomTag(item, rooms), sessions = item.members?.filter(m => !m.terminal_agent_id).length;
    const meta = [tag, last ? when(last) : "No messages", plural(item.agents.length, "agent"), sessions && plural(sessions, "session")].filter(Boolean).join(" · ");
    b.dataset.purpose = item.purpose || "general";
    b.setAttribute("aria-current", String(current));
    const key = JSON.stringify([item.title, label, count, meta]);
    if (made.dataset.key === key) return made;
    made.dataset.key = key;
    b.title = item.title;
    b.replaceChildren(node("span", item.title, "room-title"), ...(label ? [node("small", label, waits || requests ? "waits" : "")] : []),
      ...(count ? [node("span", capped(count), "unread")] : []), node("span", meta, "room-meta"));
    if (count) b.setAttribute("aria-label", [item.title, label, count + " unread", meta].filter(Boolean).join(", "));
    else b.removeAttribute("aria-label");
    more.setAttribute("aria-label", "Menu for " + [item.title, tag].filter(Boolean).join(", "));
    more.title = "Room menu";
    return made;
  }
  function roomList(r) {
    const back = view !== "rooms" && home();
    const destination = back ? { room: back.id } : { view: "rooms" };
    if (back && back === r && statusOf(r) !== listTools.status) destination.filter = listTools.status;
    linkTo(el("nav-rooms"), destination, () => bar.go(destination));
    if (reveal && rooms.some(item => item.id === reveal)) {
      listTools.reveal(rooms.find(item => item.id === reveal));
      reveal = null;
    }
    const box = el("room-list"), active = box.contains(document.activeElement) && document.activeElement;
    const at = active ? [...box.children].indexOf(active.parentElement) : -1;
    const total = rooms.reduce((n, item) => n + unread(item), 0);
    for (const id of lines.keys()) if (!rooms.some(item => item.id === id)) lines.delete(id);
    const next = listTools.pick(ordered()).map(item => line(item, item === r));
    // The same rows stay in place, so a click, a menu and the focus survive news.
    if (next.length !== box.children.length || next.some((item, i) => item !== box.children[i])) box.replaceChildren(...next);
    if (active && document.activeElement !== active) {
      if (active.isConnected) active.focus({ preventScroll: true });
      else (box.children[Math.min(at, next.length - 1)]?.firstChild || el("new-room")).focus({ preventScroll: true });
    }
    // On a phone the list is behind the menu button. Questions already have a
    // shortcut beside it, so this mark is for agent requests in other rooms.
    const asks = rooms.filter(item => item !== r).reduce((n, item) => n + requestsOf(item).length, 0);
    el("menu-btn").toggleAttribute("data-attention", asks > 0);
    el("menu-btn").setAttribute("aria-label", "Open navigation" + (asks ? ", " + plural(asks, "agent request") + " in other rooms" : ""));
    document.title = total ? "(" + capped(total) + ") Tether" : "Tether";
  }
  function detail(r) {
    el("room-detail").hidden = !r;
    el("room-empty").hidden = !!r;
    questions(isOpen(r) ? r : null);
    work.render();
    reply.render();
    chooser.refresh();
    if (!r) {
      activity(null);
      if (lost) empty(el("room-empty"), "Room not found", "The room in this link is not here. It may have been deleted, or the link belongs to another Tether. No other room was opened.",
        ...(rooms.length ? ["Open the latest room", () => select(ordered()[0].id)] : ["Create room", el("new-room").onclick]));
      else if (!ready || selected) empty(el("room-empty"), "Waiting for rooms", "Your rooms will appear when Tether syncs.");
      else if (rooms.length) empty(el("room-empty"), "Choose a room", "Choose a conversation from the room list or create a new room.",
        "Room list", () => showList(bar.current?.filter || "open"));
      else empty(el("room-empty"), "Create your first room", "Bring your agents and terminals together for one project.", "Create room", el("new-room").onclick);
      return;
    }
    if (picker.open) refreshLinks();
    el("room-name").textContent = r.title;
    // Invited sessions are not agents, so they are counted apart.
    const joined = (r.members || []).filter(m => m.state === "joined").length;
    el("toggle-agents").textContent = joined ? "Agents " + r.agents.length + " · Sessions " + joined : "Agents (" + r.agents.length + ")";
    roster(r);
    const open = isOpen(r), more = supports("room_close");
    el("add-agent").hidden = !open;
    // With the details panel in charge, the header keeps only daily controls.
    el("rename-room").hidden = more || !open;
    el("delete-room").hidden = more;
    el("room-state").hidden = open;
    el("room-state").textContent = statusOf(r) === "closed" ? "Closed" : "Archived";
    const line = r.now ? "Now: " + r.now : r.brief || "";
    el("room-context").hidden = !line || r.purpose === "live";
    el("room-context").replaceChildren(node("strong", PURPOSES[r.purpose || "general"]), node("span", line.replace(/\s+/g, " ")));
    el("room-closed").hidden = open;
    const files = tray.count(r.id), kept = [drafts.get(r.id)?.text?.trim() || draft.value.trim() ? "unsent message" : "", files ? "attached file" + (files > 1 ? "s" : "") : ""].filter(Boolean);
    el("room-closed-text").textContent = "This room is " + statusOf(r) + ". The history is read only."
      + (kept.length ? " Your " + kept.join(" and ") + (kept.length > 1 || files > 1 ? " are" : " is") + " kept in this tab." : "");
    const back = statusOf(r) === "archived" ? "room_restore" : "room_reopen";
    el("room-reopen").textContent = CONFIRM[back][0];
    el("room-reopen").hidden = !supports(back);
    el("room-reopen").disabled = locked();
    el("room-reopen").onclick = () => edit(back);
    el("add-agent").textContent = canAdd() ? "+ Add agent" : "Set up machine";
    el("room-compose").hidden = !talkable(r);
    if (!open) closeMenu();
    drawChips(r);
    compose();
    if (menu) openMenu(menu.mode);
    activity(r);
    const invitation = open && (r.members?.find(m => m.attachment && m.id === attachedId)
      || r.members?.findLast(m => m.attachment && m.state === "invited"));
    const banner = el("room-attachment");
    banner.hidden = !invitation || (!r.messages.length && !recipients(r).length);
    if (!banner.hidden) {
      const trigger = banner.querySelector("button"), joined = invitation.state === "joined";
      banner.querySelector("span").textContent = joined ? "@" + invitation.name + " joined this room. Send a message here."
        : attachmentStatus(invitation, supports("room_session_rejoin"));
      trigger.textContent = joined ? "Message @" + invitation.name : expired(invitation) && supports("room_session_rejoin") ? "Join again"
        : invitation.join_code ? "Compare code" : "Join status";
      trigger.disabled = locked();
      trigger.onclick = () => joined ? messageSession(invitation) : chat.attachment(invitation);
    }
    if (view === "rooms") talk.draw(r, () => introduce(r),
      JSON.stringify([statusOf(r), !!r.brief, r.agents.map(a => [a.id, a.tab?.id, a.tab && setup.catalog.forTab(agentTab(a, false))?.key]), r.members?.map(m => [m.id, m.state, m.attachment, m.join_code]), chat.supported(),
        !!available().length, locked(), supports("room_note"), people.canInvite(r), machines.map(m => [m.name, machineReason(m)])]));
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
      answer.disabled = !a.question_id || a.paused || status(a) === "offline" || !reply.value.trim() || locked();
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
    else if (a.paused) answer.textContent = "Paused";
    enabled();
    if (focus && focus.dataset.question === a.question_id) queueMicrotask(() => {
      reply.focus();
      reply.setSelectionRange(focus.selectionStart, focus.selectionEnd);
    });
    return [reply, answer];
  }
  // Room links in a question open here, like the ones in the conversation.
  const links = {
    name(to) {
      const r = rooms.find(item => item.id === to.room);
      return r && (to.message ? "Message in " : "") + "# " + r.title;
    },
    open: to => visit(to, true),
  };
  // The exact session behind a question. Both open view only.
  const sessionTabs = a => [a.session && agentTab(a, true), a.terminal && agentTab(a, false)].filter(t => t && online() && dock.listed(t));
  const sessionKey = a => sessionTabs(a).map(t => [t.machine, t.session, t.tab]);
  function sessionButtons(a, open, roomId) {
    return sessionTabs(a).map(t => {
      if (t.progress) {
        const b = progressButton(a, open, false, roomId);
        b.classList.add("open-session");
        return b;
      }
      const b = terminalChoice(t, "Open " + t.tab.name, open, false, "open-session", roomId);
      b.title = t.label + " · " + t.session + " on " + t.machine;
      return b;
    });
  }
  // Leaving a question unanswered means stopping its agent, so ask first.
  // The choice belongs to one question id and goes when that question does.
  let dismissing = null;
  function dismissal(r, a) {
    const at = (box, cls) => queueMicrotask(() => {
      box?.querySelector(cls)?.focus({ preventScroll: true });
      (box?.querySelector(".dismiss-ask") || box?.querySelector(cls))?.scrollIntoView({ block: "nearest" });
    });
    const flip = (id, cls) => e => {
      const box = e.currentTarget.closest("#room-questions,#waiting");
      dismissing = id;
      questions(isOpen(room()) ? room() : null);
      attention();
      at([...box.querySelectorAll("[data-ask]")].find(c => c.dataset.ask === a.question_id), cls);
    };
    if (dismissing !== a.question_id) {
      const b = button("Dismiss", flip(a.question_id, ".keep-question"), "dismiss-question");
      b.setAttribute("aria-label", "Dismiss the question from @" + a.name);
      b.disabled = locked() || status(a) === "offline";
      return [b];
    }
    const ask = node("div", null, "dismiss-ask"), stop = button("Stop @" + a.name, () => {
      if (request("room_agent_stop", { room_id: r.id, agent_id: a.id })) dismissing = null;
    }, "danger confirm-dismiss");
    stop.disabled = locked() || status(a) === "offline";
    ask.setAttribute("role", "group");
    ask.setAttribute("aria-label", "Dismiss this question?");
    ask.append(node("span", "Dismiss without an answer? This stops @" + a.name + " until you start it again."),
      button("Keep", flip(null, ".dismiss-question"), "keep-question"), stop);
    return [ask];
  }
  function focused(box) {
    const active = document.activeElement;
    return box.contains(active) && active.dataset.question ? active : null;
  }
  function waiting(r) {
    const order = new Map(r.messages.map((m, i) => [m.id, i]));
    const at = a => order.get(a.question_id) ?? Infinity;
    return chatAgents(r).filter(a => a.state === "question" && a.question).sort((x, y) => at(x) - at(y));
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
    if (document.hidden || !viewport || Math.abs(viewport.scale - 1) > 0.01) return;
    const visual = visibleViewport();
    root.style.setProperty("--room-height", visual ? visual.height + "px" : "100dvh");
    root.style.setProperty("--room-top", (visual?.top || 0) + "px");
    root.toggleAttribute("data-keyboard", !!visual && root.clientHeight - visual.height > 120);
  }
  viewport?.addEventListener("resize", fit);
  viewport?.addEventListener("scroll", fit);
  window.addEventListener("resize", fit);
  window.addEventListener("pageshow", fit);
  document.addEventListener("visibilitychange", fit);
  // The phone message box grows with its text; CSS caps it, then it scrolls.
  function grow() {
    if (!narrow.matches) return draft.style.removeProperty("height");
    if (!draft.offsetParent) return;
    const stay = talk.atNewest();
    draft.style.height = "auto";
    draft.style.height = draft.scrollHeight + "px";
    if (stay) talk.toBottom();
  }
  function questions(r) {
    const box = el("room-questions");
    const list = online() && r ? waiting(r) : [];
    for (const id of expanded) if (!list.some(a => a.question_id === id)) expanded.delete(id);
    // Skip unchanged redraws so a phone keyboard and caret stay put while typing.
    const key = JSON.stringify([r?.id, list.map(a => [a.id, a.name, a.icon, tone(a), a.question_id, a.question, status(a), a.paused]),
      locked(), narrow.matches, list.map(sessionKey), dismissing]);
    if (key === questionsKey) return;
    questionsKey = key;
    const focus = focused(box), top = box.scrollTop;
    box.replaceChildren(...list.map(a => {
      const card = node("details", null, "question-card");
      accent(card, a);
      card.dataset.agent = a.id;
      card.dataset.ask = a.question_id;
      card.open = !narrow.matches || expanded.has(a.question_id);
      card.ontoggle = () => {
        if (!narrow.matches) return;
        if (card.open) expanded.add(a.question_id);
        else expanded.delete(a.question_id);
      };
      const words = a.question.replace(/\s+/g, " ").trim();
      const summary = node("summary");
      summary.append(portrait(a), node("strong", "@" + a.name + " needs input"), node("span", words, "question-preview"));
      const head = node("div", null, "room-row");
      const label = node("div", null, "identity");
      label.append(node("strong", "@" + a.name), node("small", "Needs input"));
      const jump = button("See in chat", () => visit({ room: r.id, message: a.question_id }, true), "see-in-chat");
      const target = { room: r.id, question: a.question_id };
      head.append(portrait(a), label, itemLink(target, "question from @" + a.name, () => bar.go(target)), jump);
      summary.onclick = () => {
        bar.push(card.open ? { room: r.id } : target);
        queueMicrotask(() => locate());
      };
      const [reply, answer] = replyBox(r, a, focus);
      const actions = node("div", null, "actions");
      if (a.paused) {
        const resume = button("Resume @" + a.name, () => request("room_agent_resume", { room_id: r.id, agent_id: a.id }));
        resume.disabled = locked();
        actions.append(resume);
      }
      actions.append(...sessionButtons(a, tab => dock.open(tab)), ...dismissal(r, a), answer);
      card.append(summary, head, prose(a.question, links), reply, actions);
      return card;
    }));
    box.hidden = !list.length;
    box.scrollTop = top;
  }
  // From an agent card to its question and reply box.
  function showQuestion(a) {
    el("toggle-agents").setAttribute("aria-expanded", "false");
    if (dock.shown()) dock.leave();
    const card = [...el("room-questions").children].find(c => c.dataset.agent === a.id);
    if (!card) return;
    bar.push({ room: selected, question: a.question_id });
    locate();
    card.open = true;
    card.scrollIntoView({ block: "nearest" });
    card.querySelector("textarea").focus({ preventScroll: true });
  }
  let waitingKey;
  function attention() {
    const list = el("waiting");
    if (online()) {
      const visible = new Set(rooms.flatMap(r => r.agents.map(a => a.question_id)));
      for (const key of answers.keys()) if (!visible.has(key)) answers.delete(key);
    }
    // "waiting" is still an active run. Only a flagged final reply creates
    // a question, exactly as in the room itself.
    const open = online() ? rooms.filter(isOpen) : [];
    const asks = open.flatMap(r => waiting(r).map(a => [r, a]));
    if (dismissing && !asks.some(([, a]) => a.question_id === dismissing)) dismissing = null;
    const count = asks.length + machines.reduce((n, m) => n + (m.prompts?.length || 0), 0);
    // Unrelated news leaves these cards alone, with their focus and selection.
    const key = JSON.stringify([asks.map(([r, a]) => [r.id, r.title, a.id, a.name, a.icon, tone(a), a.machine, a.state, a.question_id, a.question,
      status(a), a.paused, sessionKey(a), r.messages.some(m => m.id === a.question_id)]), locked(), dismissing]);
    const focus = focused(list);
    if (key !== waitingKey) list.replaceChildren();
    if (key !== waitingKey) for (const [r, a] of asks) {
      const card = node("article", null, "room-card");
      accent(card, a);
      const head = node("div", null, "room-row");
      const label = node("div", null, "identity");
      label.append(node("strong", "@" + a.name), node("small", r.title + " · " + a.machine));
      const target = { view: "input", ...a.question_id ? { question: a.question_id } : { agent: a.id } };
      label.querySelector("strong").after(itemLink(target, "input from @" + a.name, () => bar.go(target)));
      head.append(portrait(a), label, button("Open room", () => select(r.id)));
      card.append(head);
      card.dataset.ask = a.question_id;
      card.dataset.agent = a.id;
      const actions = node("div", null, "actions");
      actions.append(...sessionButtons(a, t => {
        select(r.id, undefined, true);
        dock.open(t);
      }, r.id));
      if (a.question) {
        const [reply, answer] = replyBox(r, a, focus);
        if (r.messages.some(m => m.id === a.question_id)) actions.append(button("See in chat", () => visit({ room: r.id, message: a.question_id }, true), "see-in-chat"));
        if (a.paused) {
          const resume = button("Resume @" + a.name, () => request("room_agent_resume", { room_id: r.id, agent_id: a.id }));
          resume.disabled = locked();
          actions.append(resume);
        }
        actions.append(...dismissal(r, a), answer);
        card.append(prose(a.question, links), reply);
      }
      if (actions.childElementCount) card.append(actions);
      list.append(card);
    }
    waitingKey = key;
    el("input-count").textContent = count || "";
    el("input-shortcut").hidden = !count || view === "input";
    el("input-shortcut").textContent = count + " need" + (count === 1 ? "s" : "") + " input";
    el("attention-note").textContent = !connected ? "Waiting for a connection."
      : !ready ? "Checking room questions…" : count ? "" : "No pending questions reported.";
    el("room-asks").hidden = !asks.length;
    el("room-asks").textContent = "Room questions (" + asks.length + ")";
    el("room-coverage").textContent = !online() ? "" : open.some(r => chatAgents(r).length)
      ? "Rooms show only questions flagged by chat agents." : "No chat agents in open rooms.";
    el("git-coverage").textContent = promptCoverage(machines, connected);
  }
  function providerLines(m, tag) {
    return ["codex", "claude"].flatMap(id => [node(tag, providerName(id) + " · " + providerNote(m, id)), providerHelp(m, id)]).filter(Boolean);
  }
  function updateMachines(payload) {
    const next = payload?.machines || [];
    const shape = list => JSON.stringify(list.map(m => [m.name, m.transport, m.projects, m.providers, m.error, m.reported, m.monitored, m.prompts, m.provider_status,
      m.agent_options, m.claude_profiles, m.generation, m.room_tabs, m.conversations, m.sessions.map(s => [s.name, s.exited, s.manage_id, s.changing, s.tabs, s.room_tabs])]));
    const changed = shape(machines) !== shape(next);
    machines = next;
    if (picker.open) refreshLinks();
    prompts(machines);
    drawMachines();
    chooser.machines(machines);
    setup.machines(machines);
    work.machines(machines);
    if (modal.open && (changed || (operation === "room_create" || adding) && setup.catalog.on())) {
      if (operation === "room_create" || adding) setup.refresh();
      layout();
      feedback();
    }
    if (changed) render();
    else chat.render(); // The provider can change while the tab stays the same.
  }
  function drawMachines() {
    const cards = terms.pairing.cards(machines, m => {
      const card = node("article", null, "room-card");
      card.append(node("strong", m.name), node("small", [m.transport, m.sessions.length + " sessions"].filter(Boolean).join(" · ")),
        node("div", "Projects · " + (m.projects?.join(", ") || "None allowed. Agents need one. Terminals do not.")),
        ...providerLines(m, "div"),
        ...(m.agent_options === true && m.providers?.includes("claude") && m.claude_profiles?.length
          ? [node("div", "Claude profiles · " + m.claude_profiles.join(", "))] : []),
        node("div", "New terminals · " + (m.create ? "Allowed" : "Off")),
        node("div", "Rename and end · " + (offersManagement(m) ? "Verified new sessions only" : "Off or unavailable")));
      if (m.error) card.append(node("div", m.error, "agent-error"));
      return card;
    });
    keepHelp(el("machines"), cards);
    if (!cards.length) el("machines").append(node("p", connected ? "No machines connected." : "Waiting for the server."));
    if (view === "machines") locate();
  }

  const listTarget = filter => ({ ...(bar.current?.room === selected && selected ? bar.current : { view: "rooms" }), filter });
  const listTools = createRoomList(filter => {
    if (filter) bar.push(listTarget(filter));
    render();
  }, listTarget);
  // Today as a time, earlier as a date, so the text never goes stale.
  function when(at) {
    const d = new Date(at), today = d.toDateString() === new Date().toDateString();
    return d.toLocaleString([], today ? { hour: "numeric", minute: "2-digit" } : { day: "numeric", month: "short" });
  }

  const work = createWork({
    rooms: () => rooms, open: target => visit(target, true), files: cards,
    room, supports, online, locked, request, edit,
    live(p) {
      const host = machines.find(m => m.name === p.machine);
      return !online() || !host || host.error || host.reported === false ? "offline"
        : terminals(p).some(s => s.name === p.session) ? "live" : "ended";
    },
    chooseTab(p) { edit("room_agent_add", null, null, p); },
    // Put text in the message box for one agent. Text already there stays.
    addressed(id, text) {
      if (!isOpen(room())) return;
      if (dock.shown()) dock.leave();
      const before = addressPrefix(draft.value).body.trimEnd();
      draft.value = before ? before + "\n\n" + text : text;
      remember([id]);
      render();
      draft.focus();
    },
    panel: panel => bar.push({ room: selected, panel }),
    closed(focus) {
      if (focus) bar.push(dock.target() || { room: selected });
      render();
    },
  });
  function openWork(focus) {
    el("toggle-agents").setAttribute("aria-expanded", "false");
    reply.close(false);
    work.open();
    bar.push({ room: selected, panel: work.panel() });
    locate();
    if (focus) el(focus).focus();
  }
  el("show-work").onclick = () => work.isOpen() ? work.close() : openWork();
  el("room-context").onclick = () => openWork();

  // A shared link, original source and several pins can all name one room.
  function linkedRooms(machine, session, tab) {
    const hit = t => !!t && t.machine === machine && t.session === session;
    return rooms.filter(isOpen).flatMap(r => {
      const agents = r.agents.filter(a => a.machine === machine && a.terminal === session && (!tab || sameTab(a.tab, tab)));
      const why = agents.length ? agents.map(a => "@" + a.name).join(", ")
        : tab ? "" : r.terminals?.some(hit) ? "Linked session" : hit(r.live_source) ? "Started from this session" : "";
      return why ? [{ id: r.id, title: r.title, why }] : [];
    });
  }
  function usableTabs(host, session, tab) {
    if (!host?.room_tabs || !supportsTabs() || !supports("room_update")) return [];
    const matches = host.sessions.filter(s => s.name.toLowerCase() === session.toLowerCase());
    if (matches.length !== 1 || matches[0].name !== session) return [];
    // Open rooms still offer Join room on their saved tabs. Inactive rooms
    // retain the shortcut but cannot be joined or replaced by a new room.
    const inactive = rooms.filter(r => !isOpen(r));
    return roomTabs([{ ...host, sessions: matches }], isProgress, inactive)[0]?.tabs.filter(t => !t.reason && (!tab || sameTab(t.tab, tab))) || [];
  }
  function roomLabel(host, session, tab) {
    const count = linkedRooms(host?.name, session, tab).length;
    if (count) return count === 1 ? "Open room" : "Choose room";
    return usableTabs(host, session, tab).length ? "Create room" : "Room help";
  }
  function chatTargets(host, session, pin, tab) {
    const tabs = usableTabs(host, session, pin?.tab || tab);
    const choices = rooms.filter(isOpen).flatMap(r => r.agents
      .filter(a => a.kind === "terminal" && a.machine === host?.name && a.terminal === session
        && (!pin || r.id === selected && pin.agent === a.id)
        && tabs.some(t => sameTab(t.tab, a.tab)))
      .map(a => ({ r, a })));
    const item = choices.length === 1 && tabs.length === 1 ? choices[0] : null;
    return { choices, tabs, item };
  }
  function chatLabel(host, session, pin, tab) {
    if (!online() || !chat.supported()) return "";
    const { item, tabs } = chatTargets(host, session, pin, tab);
    if (pin && !item || !tabs.length) return "";
    return item && linkedSession(item.r, item.a)?.state === "joined" ? "Message" : "Join room";
  }
  function joinChat(machine, session, pin, tab) {
    const host = () => machines.find(m => m.name === machine);
    if (locked() || !chatLabel(host(), session, pin, tab) || roomsFor.open || bar.waiting || document.hidden) return;
    const { choices, tabs, item } = chatTargets(host(), session, pin, tab);
    function enter({ r, a }) {
      roomsFor.close();
      if (!pin) select(r.id);
      const m = linkedSession(r, a);
      if (m?.state === "joined") messageSession(m);
      else chat.show(a);
    }
    if (!pin && (view !== "terminals" || !terms.available(machine, session))) return;
    if (item) return enter(item);
    if (!choices.length && tabs.length === 1 && setup.catalog.forTab(tabs[0])) return createFromTab(tabs[0], bar.current, true);
    const direct = bar.current;
    const snapshot = () => {
      const { choices, tabs } = chatTargets(host(), session, pin, tab);
      return JSON.stringify([choices.map(({r, a}) => [r.id, r.title, a.id, a.tab, linkedSession(r, a)?.id]), tabs, tabs.map(t => setup.catalog.forTab(t)?.key)]);
    };
    const offered = snapshot();
    checkChoice = () => {
      if (bar.current === direct && !bar.waiting && !document.hidden && !locked() && view === "terminals"
          && terms.available(machine, session) && chat.supported() && snapshot() === offered) return true;
      checkChoice = null;
      showChoices("Room unavailable", "The session or room changed. Check the list again.");
      return false;
    };
    const option = (label, detail, choose) => {
      const b = button("", () => {
        if (roomsFor.open && b.isConnected && checkChoice?.()) choose();
      });
      b.append(node("bdi", label), node("small", detail));
      return b;
    };
    const rows = choices.map(({r, a}) => {
      const label = a.tab.name === a.name || r.title.split(" · ").includes(a.tab.name) ? "" : a.tab.name;
      return option(r.title, [label, "@" + a.name, roomTag(r, rooms)].filter(Boolean).join(" · "), () => enter({ r, a }));
    });
    for (const t of tabs) {
      if (choices.some(({ a }) => sameTab(t.tab, a.tab))) continue;
      rows.push(option(t.tab.name, "Create and join room", () => {
        roomsFor.close();
        createFromTab(t, direct, true);
      }));
    }
    showChoices(choices.length ? (tab ? "Choose a room" : "Choose a room and tab")
      : tabs.length === 1 ? "Create a room for this tab?" : "Choose a tab for a new room", session + " on " + machine, rows);
  }
  function createFromTab(t, direct, joinChat = false) {
    const conversation = setup.catalog.forTab(t);
    if (conversation) return edit("room_create", null, null, { conversation });
    const { title: label, name } = liveNames(t), session = t.session;
    const title = label.toLowerCase() === session.toLowerCase() ? session
      : [...(session + " · " + label)].slice(0, 160).join("").trimEnd();
    request("room_create", { title, purpose: "live", agent: terminalAgent(t, name) }, { direct, joinChat });
  }

  const roomsFor = el("session-rooms"), choices = el("session-rooms-list");
  let checkChoice;
  function showChoices(title, note, rows = []) {
    el("session-rooms-title").textContent = title;
    el("session-rooms-note").textContent = note;
    el("session-rooms-cancel").textContent = rows.length ? "Cancel" : "Close";
    choices.replaceChildren(...rows);
    if (!roomsFor.open) roomsFor.showModal();
    else (choices.firstChild || el("session-rooms-cancel")).focus();
  }
  el("session-rooms-cancel").onclick = () => roomsFor.close();
  roomsFor.onclose = () => { if (!roomsFor.open) checkChoice = null; };

  function forSession(machine, session, tab) {
    if (locked() || view !== "terminals" || roomsFor.open || bar.waiting || document.hidden) return;
    const direct = bar.current, place = session + " on " + machine;
    const unavailable = reason => {
      checkChoice = null;
      showChoices("Room unavailable", place + ". " + reason);
    };
    if (!terms.available(machine, session)) return unavailable("Check that this session is still running.");
    const found = linkedRooms(machine, session, tab);
    const host = () => machines.find(m => m.name === machine);
    const tabs = () => usableTabs(host(), session, tab);
    // Do not turn an old choice into a different room or a replacement tab.
    const snapshot = () => JSON.stringify([linkedRooms(machine, session, tab), supportsTabs(),
      found.length ? null : tabs().map(t => [t, setup.catalog.forTab(t)?.key])]);
    const offered = snapshot();
    checkChoice = () => {
      if (bar.current !== direct || bar.waiting || document.hidden || locked() || view !== "terminals"
          || !terms.available(machine, session) || snapshot() !== offered) {
        unavailable("The session or its rooms changed. Close this window and check the list again.");
        return false;
      }
      return true;
    };
    function option(label, detail, choose) {
      const b = button("", () => {
        if (roomsFor.open && b.isConnected && checkChoice?.()) choose();
      });
      b.append(node("bdi", label));
      if (detail) b.append(node("small", detail));
      return b;
    }
    function openRoom(r) {
      roomsFor.close();
      bar.go({ room: r.id });
    }
    if (found.length === 1) return openRoom(found[0]);
    if (found.length) return showChoices("Choose a room", place, found.map(r =>
      option(r.title, [r.why, roomTag(r, found)].filter(Boolean).join(" · "), () => openRoom(r))));

    if (!supportsTabs() || !supports("room_update")) return unavailable("Update the Tether server to create a room from a live tab.");
    if (!host()?.room_tabs) return unavailable("Update the connector on " + machine + " to share verified Zellij tabs.");
    const usable = tabs();
    if (!usable.length) return unavailable("No verified tabs. Use a unique tab name with one live terminal pane. Check the connector and Zellij version, then try again.");
    function create(t) {
      roomsFor.close();
      createFromTab(t, direct);
    }
    if (usable.length === 1) return create(usable[0]);
    showChoices("Choose a tab", place, usable.map(t => option(t.tab.name, "", () => create(t))));
  }

  return {
    visit, locate, feedback,
    current: () => selected,
    isProgress,
    usesTerminal(machine, name) {
      const taken = value => value?.toLowerCase() === name.toLowerCase();
      return rooms.some(r => r.terminals?.some(t => t.machine === machine && taken(t.session))
        || r.agents.some(a => a.machine === machine && (taken(a.terminal) || taken(a.session))));
    },
    retireTerminal: dock.retire,
    forSession, roomLabel, joinChat, chatLabel,
    show(next) {
      view = next;
      if (next !== "rooms") { wanted = openSaved = null; notice(); talk.leave(); }
      el("workspace").hidden = ["chats", "terminals"].includes(next);
      for (const id of ["rooms", "machines", "input"]) el(id + "-view").hidden = next !== id;
      el("room-pane").hidden = next !== "rooms";
      listTools.show(next);
      fit();
      render();
    },
    welcome(payload) {
      connected = true;
      features = new Set();
      updateMachines(payload);
      refresh();
      render();
    },
    machines(payload) {
      updateMachines(payload);
    },
    drawMachines,
    frame(type, p) {
      if (type === "rooms_state") {
        clearTimeout(snapshotTimer);
        receipt = null;
        rooms = p.rooms;
        // A form sends line breaks as CR LF. Show the note as it was typed.
        for (const m of rooms.flatMap(r => r.messages)) if (m.attachments?.length) m.text = m.text.replace(/\r\n/g, "\n");
        if (Array.isArray(p.features)) {
          features = new Set(p.features);
          chatSettings = p.session_chat;
          tray.accept(p.room_file_limits);
        }
        ready = true;
        work.follow(rooms);
        terms.checkProgress();
        keep(true);
        const ids = new Set(rooms.map(r => r.id));
        for (const id of drafts.keys()) if (!ids.has(id)) drafts.delete(id);
        for (const id of marked.keys()) if (!ids.has(id)) marked.delete(id);
        quotes.forget(ids);
        const dropped = reply.forget(ids);
        tray.forget(ids);
        people.follow(ids);
        // Another browser decided first. An answer of our own is still coming.
        if (modal.open && approving() && !pending && !formRoom()?.agent_requests?.some(q => q.id === asked.id)) {
          modal.close();
          notice("The request for " + asked.name + " is not pending any more. Nothing was approved here.");
        }
        talk.forget(ids);
        // Only text written before its recipient was removed stays blocked.
        // An empty draft forgets the removed agent and uses the default.
        for (const r of rooms) {
          if (!drafts.has(r.id) && isUuid(r.id)) {
            try {
              const to = sessionStorage.getItem(recipientKey(r.id))?.split(",");
              if (to?.length && new Set(to).size === to.length && to.every(id => recipients(r).some(a => a.id === id))) {
                drafts.set(r.id, { text: "", to });
              }
            } catch {}
          }
          const entry = drafts.get(r.id);
          const text = r.id === selected ? draft.value : entry?.text;
          if (entry?.to && !text?.trim() && entry.to.some(id => !invited(r, id) && !recipients(r).some(a => a.id === id))) delete entry.to;
        }
        const gone = selected && !room();
        if (gone) {
          const linked = view === "rooms" && bar.current?.room === selected && isUuid(selected) && !bar.waiting;
          clearRoom();
          delete history.dataset.room;
          if (linked) {
            lost = true;
            bar.replace({ view: "rooms" });
          }
        }
        follow();
        if (!room()) {
          if (operation !== "room_create" && !formRoom()) modal.close();
          picker.close();
          // Only an unaddressed start can use the browser's previous room.
          // Never let background room data replace another view or a link.
          if (view === "rooms" && !bar.waiting && !wanted && !lost
              && (!bar.current || (gone && bar.current.room))) {
            selected = home()?.id;
            reveal = selected;
            bar.replace(selected ? { room: selected } : { view: "rooms" });
            draft.value = drafts.get(selected)?.text || "";
          }
        }
        if (dropped) notice("A room was deleted, and its reply draft went with it.");
        if (modal.open) {
          if (operation === "room_create" || adding) setup.refresh();
          layout();
        }
        render();
        followSaved();
      } else if (type === "room_ack" || type === "room_error") response(type, p);
    },
    reset() {
      clearTimeout(snapshotTimer);
      receipt = null;
      connected = ready = false;
      openSaved = null;
      marked.clear();
      holding = null;
      people.reset();
      uncertain();
      updateMachines();
      render();
    },
  };
}
