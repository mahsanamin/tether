// The key resolves only on the connector that advertised this conversation.
// Never select a replacement by provider, name, folder, or terminal alone.
import { providerName } from "./agents.js?v=90";
import { button, el, node, options } from "./dom.js?v=90";
import { claimedTabs, sameTab, tabKey } from "./room-tabs.js?v=90";
import { expired } from "./session-chat.js?v=90";

const matchesTab = (s, t) => s.machine === t.machine && s.terminal === t.session && sameTab(s.tab, t.tab);
const location = s => s.tab ? s.terminal + " / " + s.tab.name + " / pane " + s.pane : "No verified terminal";
const label = n => n + (n === 1 ? " session" : " sessions");
const active = { idle: "Idle", busy: "Busy", unknown: "Activity unknown" };

const shortcut = (s, a) => a?.kind === "terminal" && matchesTab(s, { machine: a.machine, session: a.terminal, tab: a.tab });
function membership(s, rooms) {
  for (const r of rooms) {
    const member = r.members?.find(m => m.attachment?.id === s.id ||
      m.terminal_agent_id && r.agents.some(a => a.id === m.terminal_agent_id && shortcut(s, a)));
    if (member) return { room: r.id, title: r.title, member, exact: member.attachment?.id === s.id };
  }
}
function status({ title, member, exact }) {
  const label = member.state === "joined" ? "Already joined" : expired(member) ? "Invitation expired" : "Invitation pending";
  return (exact ? "" : "Saved tab · ") + label + " · @" + member.name + " in “" + title + "”";
}

export function createSessionCatalog(form, ctx) {
  const modal = el("room-modal"), title = form.elements.title, list = el("catalog-results");
  const search = el("catalog-search"), machine = el("catalog-machine"), refresh = el("catalog-refresh");
  const local = el("catalog-room-session"), allSessions = el("catalog-all");
  let roomSession, scoped;
  let selected, existing, snapshot, hosts, adding, refreshing = false;
  const supported = () => ctx.supports("room_attach_session");
  const on = () => (adding ? form.elements.agent_kind : form.elements.start).value === "attach";
  const rows = () => ctx.hosts().flatMap(m => {
    if (m.error || m.reported === false || !Array.isArray(m.conversations)) return [];
    return m.conversations.filter(s => !s.tab || m.sessions.some(t => t.name === s.terminal &&
      !t.changing && !t.exited && !ctx.isProgress(m.name, t.name) && t.room_tabs?.some(tab => sameTab(tab, s.tab))))
      .map(s => ({ ...s, machine: m.name }));
  });
  function forTab(t) {
    if (!supported()) return;
    const found = rows().filter(s => matchesTab(s, t));
    if (found.length === 1) return found[0];
  }
  function problem() {
    if (!on()) return "";
    if (!supported()) return "Update the Tether server to attach a running session.";
    if (!selected) return "";
    const s = rows().find(s => s.machine === selected.machine && s.key === selected.key);
    if (!s || s.id !== selected.id || s.provider !== selected.provider ||
        !!selected.tab !== !!s.tab ||
        (selected.tab && (!matchesTab(s, { ...selected, session: selected.terminal }) || s.pane !== selected.pane))) {
      return "This session changed or went offline. Choose it again.";
    }
    const match = membership(s, ctx.rooms());
    if (match) return status(match) + ".";
    if (!existing?.agent_id && claimedTabs(ctx.rooms()).has(tabKey(s))) {
      return "This tab is already saved in a room. Use Join room on its terminal agent.";
    }
    if (existing) {
      const r = ctx.rooms().find(r => r.id === existing.room_id);
      if (!ctx.isOpen(r) || r.title !== existing.title ||
          (existing.agent_id && !r.agents.some(a => a.id === existing.agent_id && shortcut(s, a)))) {
        return "The room or its saved tab changed. Close this window and check the room.";
      }
    }
    return "";
  }
  function review(s, prior) {
    selected = s;
    existing = prior;
    if (adding) {
      const r = ctx.room();
      existing = { room_id: r.id, title: r.title };
    }
    title.value = existing?.title || s.name.slice(0, title.maxLength);
    const facts = [["Session", s.name], ["Machine", s.machine], ["Folder", s.folder || "Unknown"],
      ["Terminal", location(s)], ["Provider", providerName(s.provider)], ["Session ID", s.id]];
    el("session-facts").replaceChildren(...facts.map(([name, value]) => {
      const pair = node("div");
      pair.append(node("dt", name), node("dd", value));
      return pair;
    }));
  }
  function focus() {
    modal.scrollTop = 0;
    const narrow = matchMedia("(max-width: 640px)").matches;
    const target = selected ? (existing || narrow ? el("review-heading") : title)
      : narrow ? form.querySelector(adding ? '[name=agent_kind][value=attach]' : '[name=start][value=attach]') : search;
    target.focus({ preventScroll: true });
  }
  function card(s) {
    const item = node("article", null, "catalog-card"), info = node("div");
    const app = node("span", providerName(s.provider), "catalog-provider");
    const activity = node("div", null, "catalog-activity");
    activity.append(app, node("span", active[s.status], "state " + s.status));
    if (s.updated) {
      const date = new Date(s.updated * 1000);
      const updated = node("time", "Updated " + ctx.when(date));
      updated.dateTime = date.toISOString();
      updated.title = date.toLocaleString();
      activity.append(updated);
    }
    const details = node("div", null, "catalog-place");
    details.append(node("strong", s.machine), s.folder ? " · " + s.folder : "");
    const id = node("span", "ID " + s.id.slice(0, 10), "catalog-id");
    id.title = s.id;
    info.append(node("h3", s.name), activity, details, node("div", location(s), "catalog-place"), id);
    item.append(info);
    if (s.match) {
      info.append(node("strong", status(s.match), "catalog-membership"));
      const { member, room, exact } = s.match;
      if (exact && room === ctx.room()?.id) {
        const label = member.state === "joined" ? "Message @" + member.name : member.join_code ? "Compare code" : "Join status";
        const show = button(label, () => {
          if (show.isConnected && modal.open && on() && !selected && !ctx.locked()) ctx.showMember(member.id);
        });
        show.disabled = ctx.locked();
        show.value = s.key;
        item.append(show);
      }
      return item;
    }
    const choose = button("Choose session", () => {
      if (!choose.isConnected || !modal.open || !on() || selected || ctx.locked()) return;
      review(s);
      ctx.changed();
      focus();
    });
    choose.value = s.key;
    choose.setAttribute("aria-label", "Choose session " + s.name + " on " + s.machine + " " + s.id.slice(0, 10));
    item.append(choose);
    return item;
  }
  function draw() {
    const names = ctx.hosts().map(m => m.name);
    if (hosts !== JSON.stringify(names)) {
      const selected = scoped ? roomSession.machine : machine.value;
      const pairs = names.map(n => [n, n]);
      if (selected && !names.includes(selected)) pairs.push([selected, selected + " (offline)"]);
      options(machine, [["", "All machines"], ...pairs], selected);
      hosts = JSON.stringify(names);
    }
    // A session name alone is ambiguous across computers. Never widen a
    // room filter on refresh, even if the connector stops reporting it.
    const all = rows().filter(s => scoped
      ? s.machine === roomSession.machine && s.terminal === roomSession.session
      : !machine.value || s.machine === machine.value);
    const taken = claimedTabs(ctx.rooms());
    const available = all.map(s => ({ ...s, match: membership(s, ctx.rooms()) }))
      .filter(s => s.match ? adding && s.match.room === ctx.room()?.id : !taken.has(tabKey(s)));
    const excluded = all.length - available.length;
    const words = search.value.toLowerCase().split(/\s+/).filter(Boolean);
    const results = available.filter(s => {
      const text = [s.name, providerName(s.provider), s.folder, s.machine, s.id, location(s)].join(" ").toLowerCase();
      return words.every(word => text.includes(word));
    }).sort((a, b) => b.updated - a.updated || a.name.localeCompare(b.name) || a.id.localeCompare(b.id));
    const waiting = ctx.hosts().some(m => m.reported === false);
    const empty = !ctx.online() ? "Waiting for a connection…" : waiting && !all.length ? "Looking for running sessions…"
      : available.length ? "No matching sessions. Try a different search or machine."
      : excluded ? "All running sessions here already have a room." + (scoped ? " Try All sessions." : "")
      : !names.length ? "Connect a machine to list its running sessions."
      : scoped ? "No verified conversations in this Zellij session. Try All sessions or check the running app and update older connectors."
      : "No verified sessions here. Check the running Claude or Codex session and update older connectors. Terminal only saves a shortcut without chat.";
    const next = JSON.stringify([results, excluded, empty, refreshing, ctx.locked()]);
    if (snapshot === next) return;
    snapshot = next;
    const before = list.contains(document.activeElement) && document.activeElement.value;
    refresh.disabled = !ctx.online() || refreshing;
    refresh.textContent = refreshing ? "Refreshing…" : "Refresh";
    el("catalog-count").textContent = label(results.length);
    el("catalog-excluded").textContent = !excluded ? "" : label(excluded) + " already in a room " + (excluded === 1 ? "is" : "are") + " hidden.";
    el("catalog-empty").hidden = !!results.length;
    el("catalog-empty").textContent = empty;
    list.replaceChildren(...results.map(card));
    if (before) ([...list.querySelectorAll("button")].find(b => b.value === before) || search).focus({ preventScroll: true });
  }
  search.oninput = draw;
  search.onkeydown = e => { if (e.key === "Enter") e.preventDefault(); };
  function scope(here) {
    scoped = here;
    local.setAttribute("aria-pressed", String(here));
    allSessions.setAttribute("aria-pressed", String(!here));
  }
  machine.onchange = () => { scope(false); draw(); };
  local.onclick = () => {
    scope(true);
    hosts = null;
    draw();
  };
  allSessions.onclick = () => {
    scope(false);
    machine.value = "";
    draw();
  };
  refresh.onclick = () => {
    if (!ctx.online() || refreshing) return;
    refreshing = true;
    draw();
    ctx.refreshCatalog();
  };
  el("session-back").onclick = () => {
    if ((existing && !adding) || ctx.locked()) return;
    selected = existing = null;
    title.value = "";
    ctx.changed();
    focus();
  };
  return {
    on, supported, problem, forTab, focus,
    open(t, add = false, session) {
      adding = add;
      roomSession = session;
      scope(!!session);
      el("catalog-scope").hidden = !session;
      local.textContent = session ? session.session + " · " + session.machine : "";
      selected = existing = snapshot = hosts = null;
      refreshing = false;
      search.value = machine.value = "";
      if (!adding && supported()) form.elements.start.value = "attach";
      if (t) review(t.conversation, t.existing);
    },
    reported() { refreshing = false; },
    layout(creating, add) {
      const show = (creating || add) && on(), review = show && !!selected;
      modal.toggleAttribute("data-catalog", (creating || add) && (supported() || on()));
      modal.toggleAttribute("data-attaching", show);
      title.readOnly = !!(show && existing);
      el("session-catalog").hidden = el("session-catalog").disabled = !show || review;
      el("session-review").hidden = el("review-session").hidden = !review;
      el("session-back").hidden = !!existing && !adding;
      el("room-submit").hidden = show && !review;
      if (creating) el("modal-heading").textContent = show && existing ? "Join room" : supported() ? "Create a room" : "Create room";
      if (show && !review) draw();
    },
    savedRoom: () => on() && existing,
    selecting: () => on() && !selected,
    body() {
      const attach = { machine: selected.machine, key: selected.key };
      if (!existing) return { title: title.value.trim(), attach };
      const data = { room_id: existing.room_id, attach };
      if (existing.agent_id) data.agent_id = existing.agent_id;
      return data;
    },
  };
}
