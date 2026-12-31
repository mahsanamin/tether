// Invited sessions of a room: who they are, what they last read, the agents
// they suggest and how to invite another one. Every change is one choice by the
// person here. Nothing a session writes can approve, resume or start anything.
import { portrait } from "./identity.js?v=102";
import { quotaSession } from "./quota.js?v=102";
import { providerName } from "./agents.js?v=102";
import { button, el, node, same } from "./dom.js?v=102";
import { address, commands, joinPrompt, keepRecent, KINDS, nameProblem, newSecret, pruneRecent, recent, saveFile } from "./invites.js?v=102";
import { copyText, isUuid, itemLink } from "./links.js?v=102";
import { decided, openWait, unread } from "./records.js?v=102";
import { excerpt, sender } from "./turns.js?v=102";
import { serveOrigin } from "./signin.js?v=102";

const count = (n, what) => n + " " + what + (n === 1 ? "" : "s");

// ctx: rooms(), room(), supports(name), online(), locked(), isOpen(room),
// when(time), request(type, data, extra), waiting(type) for a request of that
// type in flight, retry() and dismiss() for it, clear() for an old error,
// review(request) to open the agent form, reveal() to show the panel,
// open(target) to go to a message, showAgent(room id, agent id) for its card,
// notice(text) for something that changed elsewhere.
export function createMembers(ctx) {
  const panel = el("room-members"), asks = el("agent-requests"), past = el("agent-decisions"), bar = el("request-notice");
  const dialog = el("invite-dialog"), form = el("invite-form"), fields = form.elements, confirm = el("member-dialog");
  const here = address(serveOrigin ? new URL(serveOrigin) : location), opened = new Set();
  const members = r => r?.members || [], requests = r => r?.agent_requests || [];
  const canInvite = r => ctx.isOpen(r) && ctx.supports("room_member_invite") && here.ok;
  const sends = type => ctx.supports(type) && !ctx.locked();

  // Rebuild a box only when what it shows changed, and keep keyboard focus.
  const keys = new Map();
  function redraw(box, key, make) {
    const text = JSON.stringify(key);
    if (keys.get(box) === text) return;
    keys.set(box, text);
    const at = box.contains(document.activeElement) ? document.activeElement.dataset.focus : null;
    box.replaceChildren(...make());
    if (at) [...box.querySelectorAll("[data-focus]")].find(b => b.dataset.focus === at)?.focus({ preventScroll: true });
  }
  function act(label, id, cls, on, run) {
    const b = button(label, run, cls);
    b.dataset.focus = cls + id;
    b.disabled = !on;
    return b;
  }

  // ---------- sessions ----------
  function reads(r, m) {
    const start = { latest: "Can read messages after its invitation.", recent: "Can read the 12 messages before its invitation and newer ones." }[m.start_from];
    const first = r.messages.find(item => item.id === m.start_from);
    return start || (first ? "Can read from “" + excerpt(first.text, 60) + "” on." : "Can read from a message that is no longer kept.");
  }
  // What the room knows. A session can be closed without Tether noticing.
  function progress(r, m) {
    if (m.state !== "joined") return { text: "The invitation has not been used yet." };
    const last = r.messages.findLast(item => sender(item).id === m.id), state = unread(r, m, ctx.when);
    return { ...state, text: state.text + (last ? " Last post " + ctx.when(last.at) + "." : "") };
  }
  // Only a joined session in an open room can have a wait.
  const canWait = (r, m) => m.state === "joined" && ctx.isOpen(r);
  // Waits start and stop often. Only their text changes, so a new one never
  // rebuilds a row while someone is using its buttons.
  function waits(r) {
    for (const m of members(r)) {
      const note = [...panel.querySelectorAll("[data-member]")].find(c => c.dataset.member === m.id)?.querySelector(".member-wait");
      if (!note) continue;
      const { state, text } = openWait(r, m, ctx.online());
      note.dataset.wait = state;
      if (note.textContent !== text) note.textContent = text;
    }
  }
  function row(r, m, linked) {
    const state = progress(r, m);
    const item = linked ? node("details", null, "member-row member-more linked-chat") : node("article", null, "member-row");
    item.dataset.member = m.id;
    const link = itemLink({ room: r.id, member: m.id }, "session " + m.name);
    if (linked) {
      item.append(node("summary", "Chat settings · " + KINDS[m.kind]), link);
      if (m.state === "joined") item.append(node("small", "The session must read or wait for messages to reply."));
    } else {
      const head = node("div", null, "room-row"), who = node("div", null, "identity");
      who.append(node("strong", m.name), link, node("small", (KINDS[m.kind] || "Session") + " session"));
      const activity = ctx.memberState(r, m);
      const label = activity ? ctx.memberLabels[activity] : m.state === "joined" ? "Joined" : "Invited";
      const picture = m.state === "joined" && ctx.supports("room_member_update")
        ? ctx.editablePortrait({ ...m, sessionMember: true, provider: m.kind }) : sessionMark(m);
      head.append(picture, who, node("span", label, "state member-state " + (activity || m.state)));
      item.append(head);
    }
    if (m.lead) item.append(node("div", "Lead. It can pause agents, and only you can resume them.", "member-lead-note"));
    if (!linked && canWait(r, m)) item.append(node("small", null, "member-wait"));
    item.append(node("small", state.text, "member-progress"));
    if (state.message) {
      // Only this page moves. What the session has read stays as it is.
      const go = act(state.label, m.id, "member-unread", true, () => ctx.open({ room: r.id, message: state.message }));
      go.setAttribute("aria-label", state.label + " for " + m.name);
      item.append(go);
    }
    item.append(node("small", reads(r, m)));
    if (!ctx.isOpen(r)) return item;
    const quota = !linked && quotaSession();
    if (quota) item.append(quota);
    const guideButton = m.attachment
      ? act(m.join_code ? "Compare code" : "Join status", m.id, "member-guide", !ctx.locked(), () => ctx.chat.attachment(m))
      : linked
      ? act(m.state === "joined" ? "Listen again" : "Join prompt", m.id, "member-guide", ctx.chat.supported() && !ctx.locked(), () => ctx.chat.show(linked))
      : act("Join guide", m.id, "member-guide", true, () => showGuide({ room: r.id, member: m.id, name: m.name, kind: m.kind }));
    guideButton.setAttribute("aria-label", guideButton.textContent + " for " + m.name);
    const lead = members(r).find(o => o.lead), more = linked ? item : node("details", null, "member-more"), rest = node("div", null, "actions");
    more.open = opened.has(m.id);
    more.ontoggle = () => more.open ? opened.add(m.id) : opened.delete(m.id);
    if (m.state === "joined") {
      const b = act(m.lead ? "Remove as lead" : "Make lead", m.id, "member-lead", sends("room_member_lead") && (m.lead || !lead), () => askLead(r, m));
      if (!m.lead && lead) b.title = "Remove " + lead.name + " as lead first";
      rest.append(b);
    }
    if (!linked && !m.attachment) rest.append(act("New invitation", m.id, "member-replace", sends("room_member_revoke") && canInvite(r), () => askReplace(r, m)));
    rest.append(act("Revoke", m.id, "member-revoke danger", sends("room_member_revoke"), () => askRevoke(r, m)));
    if (linked) {
      if (m.state === "joined" && !m.attachment) rest.prepend(guideButton);
      item.append(rest);
      return item;
    }
    const summary = node("summary", "More");
    summary.dataset.focus = "more" + m.id;
    summary.setAttribute("aria-label", "More for " + m.name);
    more.append(summary, rest);
    const actions = node("div", null, "actions");
    if (m.state !== "joined" || !m.attachment) actions.append(guideButton);
    if (canWait(r, m) && ctx.supports("room_member_message")) {
      actions.append(act("Message", m.id, "message-session", !ctx.locked(), () => ctx.message(m)));
    }
    if (canWait(r, m) && !m.attachment) {
      const steps = act("Wait steps", m.id, "member-steps", true, () => showGuide({ room: r.id, member: m.id, name: m.name, kind: m.kind }, true));
      steps.setAttribute("aria-label", "Wait steps for " + m.name);
      actions.append(steps);
    }
    item.append(actions, more);
    return item;
  }
  function people(r) {
    const on = ctx.supports("room_member_invite"), list = members(r).filter(m => !m.terminal_agent_id), kept = on ? recent() : [];
    panel.hidden = !on && !ctx.supports("room_note") && !list.length;
    if (panel.hidden) return;
    const states = kept.map(p => {
      const home = ctx.rooms().find(item => item.id === p.room), m = members(home).find(item => item.id === p.member);
      return [p, home?.title, m?.state, ctx.isOpen(home)];
    });
    redraw(panel, [r.id, on, ctx.supports("room_member_update"), ctx.isOpen(r), ctx.locked(), members(r).length, members(r).find(m => m.lead)?.id,
      list, list.map(m => [progress(r, m), reads(r, m), ctx.memberState(r, m)]), states], () => {
      const head = node("div", null, "room-row"), parts = [head], heading = node("strong", "Invited sessions" + (list.length ? " (" + list.length + ")" : ""));
      heading.id = "members-title";
      head.append(heading);
      if (on && ctx.isOpen(r)) {
        const b = act("+ Invite", "", "invite-session", sends("room_member_invite") && here.ok, () => invite());
        b.id = "invite-session";
        b.setAttribute("aria-label", "Invite a session");
        head.append(b);
      }
      if (!on && ctx.supports("room_note")) {
        const off = node("p", "To invite a Codex or Claude Code session, enable Tailscale Serve login or set a private server.auth_token in config.yaml and restart Tether.");
        off.id = "members-off";
        parts.push(off);
      } else if (on && !here.ok) parts.push(node("p", here.problem));
      else if (!members(r).length) parts.push(node("p", "A Codex or Claude Code session you already use can read this room and post in it. A pinned or shared terminal has not joined."));
      if (list.length && !ctx.isOpen(r)) parts.push(node("p", "Sessions have no access until you reopen the room."));
      parts.push(...list.map(m => row(r, m)));
      if (list.some(m => m.state === "joined")) parts.push(node("p", "Joined means the invitation was used. Unread means its tools have not fetched the message."
        + (list.some(m => canWait(r, m)) ? " An open wait is a wait command that is connected now. A session can run without one." : "")
        + " Tether cannot tell whether a session will reply."));
      if (states.length) parts.push(history(states));
      return parts;
    });
  }
  function history(states) {
    const box = node("details"), summary = node("summary", "Recent join prompts (" + states.length + ")");
    box.id = "recent-prompts";
    box.open = opened.has("recent");
    box.ontoggle = () => box.open ? opened.add("recent") : opened.delete("recent");
    summary.dataset.focus = "recent";
    box.append(summary, ...states.map(([p, title, state, open]) => {
      const item = node("div", null, "recent-row"), who = node("div", null, "identity"), again = state === "joined";
      who.append(node("strong", p.name), node("small", title + " · " + (!state ? "Access removed" : !open ? "Room not open" : again ? "Joined" : "Not joined yet")));
      const b = act(again ? "Copy catch-up" : "Copy prompt", p.member, "copy-prompt", !!state && open, async () => {
        if (!await copyText(joinPrompt(p, again))) return showGuide(p);
        b.textContent = "Copied";
        setTimeout(() => { b.textContent = again ? "Copy catch-up" : "Copy prompt"; }, 2000);
      });
      b.setAttribute("aria-label", b.textContent + " for " + p.name + " in " + title);
      item.append(who, b);
      return item;
    }));
    return box;
  }

  // ---------- agents that sessions suggest ----------
  const from = (r, q) => members(r).find(m => m.id === q.member_id)?.name || "A session";
  function suggestions(r) {
    const list = requests(r), open = ctx.isOpen(r);
    asks.hidden = !list.length;
    redraw(asks, [r.id, open, list, list.map(q => from(r, q)), ctx.locked()], () => !list.length ? [] : [
      node("strong", "Agent requests (" + list.length + ")"),
      node("p", open ? "Suggestions only. You choose every setting, and nothing starts." : "Reopen the room to decide."),
      ...list.map(q => {
        const card = node("article", null, "request-card"), actions = node("div", null, "actions");
        card.dataset.request = q.id;
        card.append(node("strong", q.name + " · " + providerName(q.provider)), node("small", "From " + from(r, q) + ", " + ctx.when(q.at)), node("div", q.reason, "request-reason"));
        card.firstChild.append(itemLink({ room: r.id, request: q.id }, "request for " + q.name));
        if (!open) return card;
        const review = act("Review", q.id, "review-request", sends("room_agent_request_approve"), () => ctx.review(q));
        const reject = act("Reject", q.id, "reject-request", sends("room_agent_request_reject"),
          () => ctx.request("room_agent_request_reject", { room_id: r.id, agent_request_id: q.id }));
        review.setAttribute("aria-label", "Review the request for " + q.name);
        reject.setAttribute("aria-label", "Reject the request for " + q.name);
        actions.append(review, reject);
        card.append(actions);
        return card;
      })]);
    bar.hidden = !list.length || !open;
    redraw(bar, [r.id, open, list.map(q => [q.id, from(r, q)])], () => !list.length ? [] : [
      node("span", list.length === 1 ? from(r, list[0]) + " suggests an agent." : count(list.length, "agent request") + "."),
      act("Review", "", "show-requests", true, () => {
        ctx.reveal();
        const first = asks.querySelector(".review-request");
        first?.scrollIntoView({ block: "nearest" });
        first?.focus({ preventScroll: true });
      })]);
  }

  // Decided suggestions stay apart from pending ones, newest first and folded.
  function decisions(r) {
    const list = (r.agent_decisions || []).map(d => ({ ...decided(r, d), id: d.id, at: d.at })).reverse(), fold = "decisions" + r.id;
    past.hidden = !list.length;
    redraw(past, [r.id, list], () => {
      if (!list.length) return [];
      const box = node("details"), summary = node("summary", "Earlier agent decisions (" + list.length + ")");
      box.open = opened.has(fold);
      box.ontoggle = () => box.open ? opened.add(fold) : opened.delete(fold);
      summary.dataset.focus = "decisions";
      box.append(summary, ...list.map(d => {
        const item = node("article", null, "decision-row"), head = node("div", null, "room-row"), at = new Date(d.at);
        item.dataset.decision = d.id;
        item.dataset.outcome = d.outcome;
        head.append(node("strong", d.title), node("span", d.state, "state"));
        item.append(head, ...d.lines.map(text => node("small", text)));
        if (!Number.isNaN(at.getTime())) {
          const time = node("time", at.toLocaleString([], { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" }));
          time.dateTime = d.at;
          item.append(time);
        }
        if (d.agent) {
          const go = act("Show agent", d.id, "decision-agent", true, () => ctx.showAgent(r.id, d.agent));
          go.setAttribute("aria-label", "Show agent " + d.title);
          item.append(go);
        }
        return item;
      }));
      return [box];
    });
  }

  // ---------- named confirmations ----------
  let asking = null;
  function ask(question) {
    if (ctx.locked()) return;
    asking = question;
    el("member-title").textContent = question.title;
    el("member-text").textContent = question.text;
    el("member-confirm").textContent = question.act;
    confirm.showModal();
    settle();
    el("member-cancel").focus();
  }
  // A confirmation only counts for the member it showed, as it was then.
  function about(r, m, question) {
    const { id } = r, shown = [m.id, m.name, m.state, m.lead, r.title];
    ask({ ...question, valid() {
      const now = ctx.rooms().find(item => item.id === id), other = members(now).find(item => item.id === m.id);
      return ctx.isOpen(now) && !!other && same(shown, [other.id, other.name, other.state, other.lead, now.title]);
    } });
  }
  function settle() {
    if (!confirm.open) return;
    if (ctx.online() && !asking.valid()) {
      confirm.close();
      return ctx.notice("This changed in another browser, so nothing was done. Check the list and try again.");
    }
    el("member-confirm").disabled = ctx.locked();
    el("member-note").textContent = ctx.online() ? "" : "Offline. Nothing was changed.";
  }
  el("member-cancel").onclick = () => confirm.close();
  el("member-confirm").onclick = () => {
    if (!confirm.open || el("member-confirm").disabled) return;
    const { run } = asking;
    confirm.close();
    run();
  };
  const askLead = (r, m) => about(r, m, m.lead ? {
    title: "Remove " + m.name + " as lead?", act: "Remove as lead",
    text: "It can no longer pause agents in “" + r.title + "”. Paused agents stay paused until you resume them.",
    run: () => ctx.request("room_member_lead", { room_id: r.id, member_id: m.id, lead: false }),
  } : {
    title: "Make " + m.name + " the lead?", act: "Make lead",
    text: "It can then pause any agent in “" + r.title + "”. It cannot resume agents, send them messages, add them or change permissions.",
    run: () => ctx.request("room_member_lead", { room_id: r.id, member_id: m.id, lead: true }),
  });
  const askRevoke = (r, m) => about(r, m, {
    title: "Revoke access for " + m.name + "?", act: "Revoke",
    text: "Its invitation stops working in “" + r.title + "” and its pending agent requests are removed. Its messages stay. It keeps what it already read.",
    run: () => ctx.request("room_member_revoke", { room_id: r.id, member_id: m.id }),
  });
  const askReplace = (r, m) => about(r, m, {
    title: "Replace the invitation for " + m.name + "?", act: "Revoke and continue",
    text: "The current invitation in “" + r.title + "” stops working now and its pending agent requests are removed. Then you can create a new one with the same name.",
    run() {
      let done = false;
      ctx.request("room_member_revoke", { room_id: r.id, member_id: m.id }, {
        done() { done = true; },
        // The form opens once the list no longer has the old name.
        settled() { if (done) again = { room: r.id, member: m.id, name: m.name, kind: m.kind }; },
      });
    },
  });
  let again = null;

  // ---------- invite ----------
  // ready is the only copy of an invitation. It is dropped once the file was
  // handed to the browser, when the dialog closes and when the page goes away.
  let target = null, ready = null, shown = null, error = "", warned = false, saved = "";
  const drop = () => { ready = null; };
  function shut() {
    drop();
    dialog.close();
  }
  addEventListener("pagehide", drop);
  const taken = r => [...r.agents, ...members(r)].map(item => item.name);

  function invite(message, old) {
    const r = ctx.room();
    if (!canInvite(r) || ctx.locked() || dialog.open) return;
    ctx.clear();
    form.reset();
    target = r.id;
    shown = null;
    error = "";
    fields.start.replaceChildren();
    if (old) {
      fields.name.value = old.name;
      for (const input of fields.kind) input.checked = input.value === old.kind;
    }
    starts(r, message || "latest");
    open();
    fields.name.focus();
  }
  function open() {
    warned = false;
    dialog.showModal();
    dialog.scrollTop = 0;
    draw();
  }
  function starts(r, value = fields.start.value) {
    const list = r.messages.slice(-12), kept = r.messages.find(m => m.id === value);
    if (kept && !list.includes(kept)) list.unshift(kept);
    const gone = !kept && !["latest", "recent"].includes(value), key = JSON.stringify([gone && value, list.map(m => m.id)]);
    if (fields.start.dataset.key !== key || !fields.start.options.length) {
      fields.start.dataset.key = key;
      const group = node("optgroup");
      group.label = "Start at a message";
      group.append(...list.map(m => new Option(m.author + ": " + excerpt(m.text, 60), m.id)).reverse());
      if (gone) group.prepend(new Option("A message no longer in this room", value));
      fields.start.replaceChildren(new Option("Only new messages", "latest"), new Option("The last 12 messages and new ones", "recent"),
        ...(group.childElementCount ? [group] : []));
      fields.start.value = value;
    }
    const n = value === "latest" ? 0 : value === "recent" ? Math.min(12, r.messages.length) : kept ? r.messages.length - r.messages.indexOf(kept) : 0;
    el("invite-scope").textContent = gone ? "" : (n ? "It can read " + count(n, "message") + " already here and everything written later."
      : "It can read everything written after you create the invitation.") + " That text also goes to its model provider.";
    return gone;
  }
  form.oninput = form.onchange = () => {
    error = "";
    draw();
  };
  form.onsubmit = event => {
    event.preventDefault();
    if (!dialog.open || el("invite-submit").disabled) return;
    const room = target, name = fields.name.value.trim(), kind = fields.kind.value, start = fields.start.value;
    const secret = newSecret();
    error = "";
    ctx.request("room_member_invite", { room_id: room, name, kind, secret, ...(start === "latest" ? {} : { start_from: start }) }, {
      done(ack) {
        if (!isUuid(ack.member_id)) return error = "The server did not name the new member. Check the list before trying again.";
        keepRecent({ room, member: ack.member_id, name, kind });
        if (!dialog.open || target !== room) return;
        ready = { url: here.url, room_id: room, member_id: ack.member_id, secret };
        guide({ room, member: ack.member_id, name, kind });
      },
      fail(message) { error = message; },
    });
    draw();
  };
  el("invite-retry").onclick = () => ctx.retry();
  el("invite-discard").onclick = () => {
    shut();
    ctx.notice("The invitation was not confirmed. If it appears in the list, revoke it and create a new one.");
  };
  el("invite-cancel").onclick = el("invite-close").onclick = shut;
  dialog.addEventListener("cancel", event => {
    const wait = ctx.waiting("room_member_invite");
    if (wait && !wait.uncertain) return event.preventDefault();
    if (!ready || warned) return;
    // One stray Escape should not lose the only copy.
    event.preventDefault();
    warned = true;
    draw();
  });
  dialog.addEventListener("close", () => {
    if (dialog.open) return;
    if (opener) [...panel.querySelectorAll("[data-focus]")].find(b => b.dataset.focus === opener)?.focus({ preventScroll: true });
    opener = undefined;
    drop();
    target = shown = null;
    seen = false;
    saved = "";
    if (ctx.waiting("room_member_invite")) ctx.dismiss();
    else ctx.clear();
  });
  el("invite-download").onclick = () => {
    if (!ready) return;
    saveFile(ready);
    drop();
    saved = shown.member;
    draw();
    el("invite-close").focus({ preventScroll: true });
  };

  // ---------- the guide ----------
  function block(name, text) {
    const box = node("div", null, "guide-block"), pre = node("pre", text), copy = button("Copy", async () => {
      const done = await copyText(text);
      // Without a clipboard the text is selected for a manual copy.
      if (!done) getSelection().selectAllChildren(pre);
      copy.textContent = done ? "Copied" : "Selected, copy it now";
      setTimeout(() => { copy.textContent = "Copy"; }, 2500);
    }, "copy-block");
    box.dataset.block = name;
    pre.tabIndex = 0;
    box.append(pre, copy);
    return box;
  }
  function step(title, ...parts) {
    const item = node("li");
    item.append(node("strong", title), ...parts.map(p => typeof p === "string" ? node("p", p) : p));
    return item;
  }
  function guide(p) {
    shown = p;
    warned = false;
    const text = commands(p.kind, here.socket, p.member), codex = p.kind === "codex";
    const shell = node("details"), part = (title, about, name) => [node("strong", title), node("p", about), block(name, text[name])];
    shell.append(node("summary", "Use the shell: catch up, wait and more"),
      node("p", "In a trusted terminal, not one the session can use. The shell and the session share this invitation and what it has read. If a command is not known, update the Tether folder and run uv sync there."),
      ...part("Join", "Set your Tether folder in the first line. The other commands use it for as long as this terminal is open.", "shell"),
      ...part("Catch up", "Shows every kept message the invitation allows, also those already read. Use it too when the last read message is no longer kept.", "read"),
      ...part("Wait for a mention", "Runs until a message says @" + p.name + ", then shows it and stops. Remove --mentions to stop at any new post instead. Press Ctrl-C to stop earlier. If your Tether folder is not /opt/tether, run Join above first. It never replies or starts anything. Messages it passes over count as read, and Catch up shows them again.", "wait"),
      ...part("Say what it is doing", "Write the line between the quotes first. It is one line of up to 300 characters, and it shows in Work. End the command with intent --clear instead to remove it.", "intent"),
      ...part("Leave", "This is only a preview and changes nothing.", "leave"),
      node("p", "To leave for good, check that the preview names room " + p.room + " and member " + p.member
        + ". Then type the command again yourself and add --confirm, the room ID and the member ID. Leaving ends this invitation and removes its pending agent requests. Coming back needs a new one."));
    el("guide-steps").replaceChildren(
      step("Put the file away", "In your own terminal on the computer where the session runs, not in the session itself. If you downloaded the file on another computer, move it there privately first. If your browser used another folder or added a number to the name, change the SRC line.",
        block("file", text.file)),
      step("Open the session with this room", "Close the session, then run this in your own terminal in its project folder. Replace /opt/tether with your Tether folder, after uv sync there. "
        + (codex ? "For a new session, remove the word resume." : "For a new session, remove --resume.") + " Only this launch can use the room, so keep the command for next time.", block("connect", text.connect)),
      step("Check the connection", "Type /mcp in the session. tether_room should be listed."),
      step("Paste this into the session", "It has no secret in it. Tether never sends it for you.", block("prompt", joinPrompt(p))),
      step("Later, to catch up", block("again", joinPrompt(p, true))));
    el("guide-steps").after(shell);
    for (const old of [...el("guide").querySelectorAll(":scope>details")].slice(1)) old.remove();
    dialog.scrollTop = 0;
  }
  // The list can be drawn again while the guide is open, so its button is found
  // by name when the guide closes.
  let opener;
  // atWait: straight to the wait command, for someone who already joined.
  function showGuide(p, atWait) {
    if (dialog.open) return;
    opener = document.activeElement?.dataset.focus;
    target = p.room;
    seen = members(ctx.rooms().find(r => r.id === p.room)).some(m => m.id === p.member);
    guide(p);
    keepRecent(p);
    open();
    if (!atWait) return el("invite-close").focus({ preventScroll: true });
    const box = el("guide").querySelector("[data-block=wait]");
    box.closest("details").open = true;
    // Its explanation starts two lines above the command.
    box.previousElementSibling.previousElementSibling.scrollIntoView({ block: "start" });
    box.querySelector("pre").focus({ preventScroll: true });
  }

  function draw() {
    if (!dialog.open) return;
    const r = ctx.rooms().find(item => item.id === target), wait = ctx.waiting("room_member_invite"), making = !shown;
    if (ctx.online() && !wait && (!ctx.isOpen(r) || (shown && seen && !members(r).some(m => m.id === shown.member)))) {
      shut();
      return ctx.notice(making ? "The room is not open any more, so nothing was sent." : "This invitation was revoked or its room closed. Its file no longer works.");
    }
    form.hidden = !making;
    el("guide").hidden = making;
    el("invite-title").textContent = making ? "Invite a session" : ready || saved === shown.member ? "Set up " + shown.name : "Join guide for " + shown.name;
    el("invite-where").textContent = (r ? "Room: " + r.title : "") + (making ? "" : " · ID " + shown.room);
    el("invite-local").hidden = !here.local;
    if (making) {
      const gone = r && starts(r), wrong = r ? nameProblem(fields.name.value.trim(), taken(r)) : "";
      el("invite-fields").disabled = !!wait;
      el("invite-submit").disabled = !!wait || ctx.locked() || !ctx.supports("room_member_invite") || !!wrong || gone || !fields.name.value.trim();
      el("invite-retry").hidden = el("invite-discard").hidden = !wait?.uncertain;
      el("invite-retry").disabled = !ctx.online() || !ctx.supports("room_member_invite");
      el("invite-cancel").hidden = !!wait?.uncertain;
      el("invite-cancel").disabled = !!wait;
      const text = wait?.uncertain ? "Not confirmed. Retry sends the same invitation again and cannot create two."
        : wait ? "Creating the invitation…" : !ctx.online() ? "Offline. Reconnecting…" : error || wrong
        || (gone ? "The starting message is no longer in this room. Choose another." : "");
      if (el("invite-status").textContent !== text) el("invite-status").textContent = text;
      return;
    }
    el("invite-file").hidden = !ready && saved !== shown.member;
    el("invite-download").hidden = !ready;
    const text = ready ? warned ? "Not downloaded yet. If you close this now, the invitation is lost and you need a new one."
      : "This file lets its holder into the room as " + shown.name + ". Tether cannot show it again."
      : "Handed to your browser. If it was not saved, close this and choose More, then New invitation.";
    if (el("invite-file-note").textContent !== text) el("invite-file-note").textContent = text;
    el("invite-close").textContent = ready ? "Close without the file" : "Done";
  }

  // The first snapshot after an answer has the new member. Earlier ones do not.
  let seen = false;
  const reach = (box, at) => {
    box?.scrollIntoView({ block: "nearest" });
    at?.focus({ preventScroll: true });
  };
  return {
    invite, canInvite, linked: row,
    // Bring one session or request of the open room into view.
    show(id) {
      const card = [...el("roster").querySelectorAll("[data-member]"), ...asks.querySelectorAll("[data-request]")].find(c => [c.dataset.member, c.dataset.request].includes(id));
      if (card?.matches("details")) card.open = true;
      reach(card, card?.querySelector("button:enabled,summary"));
    },
    render() {
      const r = ctx.room();
      if (shown) seen ||= members(ctx.rooms().find(item => item.id === shown.room)).some(m => m.id === shown.member);
      else seen = false;
      settle();
      draw();
      if (!r) {
        bar.hidden = true;
        return;
      }
      suggestions(r);
      people(r);
      waits(r);
      decisions(r);
      // The new invitation follows the one that was just revoked.
      if (again && !ctx.locked()) {
        if (again.room !== r.id) again = null;
        else if (!members(r).some(m => m.id === again.member)) {
          const old = again;
          again = null;
          invite(null, old);
        }
      }
    },
    follow(ids) { pruneRecent(ids); },
    reset() { again = null; },
  };
}

// Preserve the initial for older sessions without an appearance.
export function sessionMark(member) {
  if (member.icon || member.color) return portrait({ ...member, provider: member.kind });
  const name = member.name || member;
  const mark = node("span", name.slice(0, 1).toUpperCase(), "portrait session");
  mark.setAttribute("aria-hidden", "true");
  return mark;
}
