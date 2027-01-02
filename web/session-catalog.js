// The key resolves only on the connector that advertised this conversation.
// Never select a replacement by provider, name, folder, or terminal alone.
import { providerName } from "./agents.js?v=104";
import { button, el, node, options } from "./dom.js?v=104";
import { claimedTabs, liveSessions, roomTabs, sameTab, selectedSession, sessionOptions, tabKey } from "./room-tabs.js?v=104";
import { expired } from "./session-chat.js?v=104";

const matchesTab = (s, t) => s.machine === t.machine && s.terminal === t.session && sameTab(s.tab, t.tab);
const location = s => s.tab ? s.terminal + " / " + s.tab.name + " / pane " + s.pane : "No verified terminal";
const label = n => n + (n === 1 ? " session" : " sessions");
const active = { idle: "Idle", busy: "Busy", unknown: "Activity unknown" };

const shortcut = (s, a) => a?.kind === "terminal" && matchesTab(s, { machine: a.machine, session: a.terminal, tab: a.tab });
const holds = (s, r, m) => m.attachment?.id === s.id ||
  !!m.terminal_agent_id && r.agents.some(a => a.id === m.terminal_agent_id && shortcut(s, a));
// Its own room keeps the saved tab of an expired invitation, so it can be offered there.
const lapsed = (s, r) => !!r?.members?.some(m => expired(m) && holds(s, r, m));
function membership(s, rooms) {
  for (const r of rooms) {
    // An expired invitation holds nothing. The server replaces it on the next one.
    const member = r.members?.find(m => !expired(m) && holds(s, r, m));
    if (member) return { room: r.id, title: r.title, member, exact: member.attachment?.id === s.id };
  }
}
function status({ title, member, exact }) {
  const label = member.state === "joined" ? "Already joined" : "Invitation pending";
  return (exact ? "" : "Saved tab · ") + label + " · @" + member.name + " in “" + title + "”";
}

export function createSessionCatalog(form, ctx) {
  const modal = el("room-modal"), title = form.elements.title, list = el("catalog-results");
  const search = el("catalog-search"), machine = el("catalog-machine"), refresh = el("catalog-refresh");
  const scope = el("catalog-session");
  let current, sessions = [];
  let selected, existing, snapshot, hosts, adding, refreshing = false;
  const supported = () => ctx.supports("room_attach_session");
  const on = () => (adding ? form.elements.agent_kind : form.elements.start).value === "attach";
  const rows = () => ctx.hosts().flatMap(m => {
    if (m.error || m.reported === false || !Array.isArray(m.conversations)) return [];
    const live = liveSessions(m, ctx.isProgress);
    return m.conversations.filter(s => !s.tab || live.some(t => t.name === s.terminal && t.room_tabs?.some(tab => sameTab(tab, s.tab))))
      .map(s => ({ ...s, machine: m.name }));
  });
  function forTab(t) {
    if (!supported()) return;
    const found = rows().filter(s => matchesTab(s, t));
    if (found.length === 1) return found[0];
  }
  const byId = id => supported() ? rows().find(s => s.id === id) : undefined;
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
    if (!existing?.agent_id && !lapsed(s, ctx.room()) && claimedTabs(ctx.rooms()).has(tabKey(s))) {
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
    if (current) {
      info.append(node("h3", s.tab.name), activity);
      if (!s.match && s.tab.name !== s.name) info.append(node("div", s.name, "catalog-place"));
    } else info.append(node("h3", s.name), activity, details, node("div", location(s), "catalog-place"), id);
    item.append(info);
    if (s.match) {
      if (!current || !s.match.exact || s.match.member.state !== "joined") {
        info.append(node("strong", status(s.match), "catalog-membership"));
      } else activity.append(node("span", "Joined", "catalog-membership"));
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
    const choose = button(current ? "Choose tab" : "Choose session", () => {
      if (!choose.isConnected || !modal.open || !on() || selected || ctx.locked()) return;
      review(s);
      ctx.changed();
      focus();
    });
    choose.value = s.key;
    choose.setAttribute("aria-label", (current ? "Choose tab " + s.tab.name : "Choose session " + s.name) + " on " + s.machine + " " + s.id.slice(0, 10));
    item.append(choose);
    return item;
  }
  // Zellij knows the running tabs. The connector only advertises a conversation
  // when it can address that exact thread. Never infer one from a process name.
  function tabRows(all, available) {
    const host = ctx.hosts().find(m => m.name === current.machine);
    const session = host && liveSessions(host, ctx.isProgress).find(s => s.name === current.session);
    if (!session) return [];
    const [{ tabs }] = roomTabs([{ ...host, sessions: [session] }], ctx.isProgress);
    const taken = claimedTabs(ctx.rooms());
    return tabs.map(t => {
      const row = available.find(s => matchesTab(s, t));
      if (row) return row;
      const provider = session.tab_providers?.[t.tab.id];
      const used = taken.has(tabKey(t)) || all.some(s => matchesTab(s, t));
      const enabled = ctx.supportsTabs() && (!adding || ctx.supports("room_agent_add_terminal")) &&
        ["room_session_invite", "room_session_confirm", "room_member_message"].every(ctx.supports);
      const progress = ctx.rooms().flatMap(r => r.agents).some(a => a.zellij_session && tabKey(a) === tabKey(t));
      const reason = t.reason || (progress ? "Agent progress · View only" : used ? "Already in a room" : !enabled ? "Chat invitations unavailable"
        : !provider ? "No Claude or Codex detected" : "");
      return { ...t, provider, reason, manual: true, name: t.tab.name, terminal: t.session };
    });
  }
  function tabCard(t) {
    const item = node("article", null, "catalog-card"), info = node("div");
    info.append(node("h3", t.name));
    const app = t.provider ? providerName(t.provider) + " · " : "";
    info.append(node("div", app + (t.reason || "Paste a one-time invite in this tab to join chat."), "catalog-place"));
    item.append(info);
    if (!t.reason) {
      const invite = button(adding ? "Add & get invite" : "Create room & get invite", () => {
        if (!invite.isConnected || !modal.open || !on() || selected || ctx.locked() || !ctx.online() || !current) return;
        const live = rows().filter(s => s.machine === current.machine && s.terminal === current.session);
        const fresh = tabRows(live, []).find(row => tabKey(row) === tabKey(t));
        if (fresh && !fresh.reason && fresh.provider === t.provider) ctx.inviteTab(fresh, adding);
        else draw();
      });
      invite.value = tabKey(t);
      invite.disabled = ctx.locked() || !ctx.online();
      item.append(invite);
    }
    return item;
  }
  function draw() {
    const names = ctx.hosts().map(m => m.name);
    const selectedHost = current?.machine || machine.value;
    sessions = ctx.hosts().filter(m => !selectedHost || m.name === selectedHost)
      .flatMap(m => liveSessions(m, ctx.isProgress).map(s => ({ machine: m.name, session: s.name })));
    const filters = JSON.stringify([names, sessions, current, selectedHost]);
    if (hosts !== filters) {
      const pairs = names.map(n => [n, n]);
      if (selectedHost && !names.includes(selectedHost)) pairs.push([selectedHost, selectedHost + " (offline)"]);
      options(machine, [["", "All machines"], ...pairs], selectedHost);
      sessionOptions(scope, sessions, current, selectedHost ? s => s.session : undefined);
      scope.previousElementSibling.textContent = scope.selectedOptions[0].text;
      hosts = filters;
    }
    // A session name alone is ambiguous across computers. Never widen a
    // room filter on refresh, even if the connector stops reporting it.
    const all = rows().filter(s => current
      ? s.machine === current.machine && s.terminal === current.session
      : !machine.value || s.machine === machine.value);
    const taken = claimedTabs(ctx.rooms());
    const available = all.map(s => ({ ...s, match: membership(s, ctx.rooms()) }))
      .filter(s => s.match ? adding && s.match.room === ctx.room()?.id
        : !taken.has(tabKey(s)) || adding && lapsed(s, ctx.room()));
    const excluded = all.length - available.length;
    const words = search.value.toLowerCase().split(/\s+/).filter(Boolean);
    const results = (current ? tabRows(all, available) : available).filter(s => {
      const text = [s.name, s.provider && providerName(s.provider), s.folder, s.machine, s.id, location(s)].join(" ").toLowerCase();
      return words.every(word => text.includes(word));
    });
    if (!current) results.sort((a, b) => b.updated - a.updated || a.name.localeCompare(b.name) || a.id.localeCompare(b.id));
    const waiting = ctx.hosts().some(m => m.reported === false);
    const empty = !ctx.online() ? "Waiting for a connection…" : waiting && !all.length ? "Looking for running sessions…"
      : current && words.length ? "No matching tabs. Check the tab name."
      : available.length ? "No matching sessions. Try a different search or machine."
      : excluded ? "All running sessions here already have a room." + (current ? " Try All sessions." : "")
      : !names.length ? "Connect a machine to list its running sessions."
      : current ? "No live tabs here. Refresh or choose another Zellij session."
      : "No verified sessions here. Check the running Claude or Codex session and update older connectors. Terminal only saves a shortcut without chat.";
    const next = JSON.stringify([results, current, excluded, empty, refreshing, ctx.locked(), ctx.online()]);
    if (snapshot === next) return;
    snapshot = next;
    const before = list.contains(document.activeElement) && document.activeElement.value;
    refresh.disabled = !ctx.online() || refreshing;
    refresh.textContent = refreshing ? "Refreshing…" : "Refresh";
    el("catalog-count").textContent = current ? results.length + (results.length === 1 ? " tab" : " tabs") : label(results.length);
    el("catalog-excluded").textContent = current || !excluded ? "" : label(excluded) + " already in a room " + (excluded === 1 ? "is" : "are") + " hidden.";
    el("catalog-empty").hidden = !!results.length;
    el("catalog-empty").textContent = empty;
    list.classList.toggle("scoped", !!current);
    list.replaceChildren(...results.map(s => s.manual ? tabCard(s) : card(s)));
    if (before) ([...list.querySelectorAll("button")].find(b => b.value === before) || search).focus({ preventScroll: true });
  }
  search.oninput = draw;
  search.onkeydown = e => { if (e.key === "Enter") e.preventDefault(); };
  machine.onchange = () => { current = null; draw(); };
  scope.onchange = () => {
    current = selectedSession(scope, sessions);
    if (current) machine.value = current.machine;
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
    on, supported, problem, forTab, byId, focus,
    open(t, add = false, session) {
      adding = add;
      current = session;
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
