// One explicit change to a live Zellij session. The list identifies the
// session. Only the reply to this browser's request confirms the change.
import { el } from "./dom.js?v=101";

export function requestId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)),
    v => v.toString(16).padStart(2, "0")).join("");
}

const token = value => typeof value === "string" && /^[0-9a-f]{32}$/.test(value);
const validName = name => /^[A-Za-z][A-Za-z0-9_-]{0,31}$/.test(name);
const reserved = name => /^(?:room-|term-|help$|options$|web_server_bus$)/i.test(name);
const sameName = (a, b) => a.toLowerCase() === b.toLowerCase();

export function offersManagement(m) {
  return m?.manage === true && m.create === true && token(m.generation) && typeof m.name === "string"
    && /^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$/.test(m.name);
}

function complete(m) {
  return m.reported === true && !m.error && m.sessions.length <= 200
    && m.sessions.every(s => typeof s.name === "string" && typeof s.exited === "boolean");
}

// Bind the stream when it is opened. A later list must never upgrade a
// name-only selection or substitute another session of the same name.
export function identity(m, name) {
  if (!offersManagement(m) || !complete(m)) return null;
  if (!/^term-[a-f0-9]{8}$/.test(name) && (!validName(name) || reserved(name))) return null;
  const matches = m.sessions.filter(s => sameName(s.name, name)), row = matches[0];
  if (matches.length !== 1 || row.name !== name || row.exited || !token(row.manage_id)
    || m.sessions.some(s => s !== row && s.manage_id === row.manage_id)) return null;
  return { generation: m.generation, manage_id: row.manage_id };
}

export const sameIdentity = (a, b) => a?.generation === b?.generation && a?.manage_id === b?.manage_id;

export function createManagement(ctx) {
  const dialog = el("manage-dialog"), input = el("manage-name"), confirm = el("manage-confirm");
  const more = el("term-more"), notice = el("manage-notice");
  const message = el("manage-result"), dismissNotice = el("manage-dismiss");
  const earlier = [];
  let asking = null, pending = null;

  function tell(state, text) {
    // A later request can use the banner without losing an unresolved warning.
    if (notice.dataset.state === "unconfirmed") earlier.push(message.textContent);
    notice.dataset.state = state;
    message.textContent = text;
    dismissNotice.hidden = state === "pending";
    dismissNotice.textContent = earlier.length ? `Dismiss (${earlier.length} more)` : "Dismiss";
    notice.hidden = false;
  }
  function clearNotice() {
    delete notice.dataset.state;
    if (earlier.length) return tell("unconfirmed", earlier.pop());
    message.textContent = "";
    notice.hidden = true;
  }
  dismissNotice.onclick = clearNotice;

  function unavailable(t) {
    const m = ctx.host(t.machine);
    if (t.progress) return "Agent progress is read only. It cannot be renamed or ended here.";
    if (!m) return "Computer offline. Check the session list when it reconnects.";
    if (!offersManagement(m)) return "Rename and end are off or unavailable on this computer. See Connect a computer in Machines.";
    if (!complete(m)) return "Rename and end need a complete list of up to 200 sessions.";
    if (!t.identity || !sameIdentity(t.identity, identity(m, t.session))) {
      return "Rename and end apply only to live sessions this connector started and can still verify.";
    }
    if (!t.stream) return "Rename and end need an open, live session.";
    if (pending || ctx.creating()) return "Wait for the pending terminal change to finish.";
    return "";
  }

  function problem(t, name) {
    if (!validName(name)) return "Start with a letter. Use up to 32 letters (A-Z, a-z), digits, hyphens or underscores.";
    if (reserved(name)) return "That name is reserved. Avoid room-, term-, help, options and web_server_bus.";
    if (ctx.host(t.machine).sessions.some(s => sameName(s.name, name))) return "A live or exited session already uses that name. Choose another.";
    if (ctx.inRoom(t.machine, name)) return "A room already uses that name on this computer. Choose another.";
    return "";
  }

  function dismiss() {
    asking = null;
    input.value = "";
    confirm.disabled = true;
    dialog.close();
    more.querySelector("summary").focus({ preventScroll: true });
  }

  function update() {
    const t = ctx.current(), why = t && unavailable(t);
    el("term-manage").hidden = el("term-rename").disabled = el("term-end").disabled = !t || !!why;
    el("manage-reason").hidden = !why;
    el("manage-reason").textContent = why || "";
    if (!dialog.open) return;
    if (!asking || why || asking.target !== t || asking.stream !== t.stream || document.hidden) {
      dismiss();
      tell("changed", "The terminal changed or disconnected. Nothing was requested. Check the list and open it again.");
      return;
    }
    const end = asking.action === "end", name = input.value;
    const error = !name ? "" : end ? (name === t.session ? "" : "Enter the session name exactly, including capitals.") : problem(t, name);
    el("manage-help").textContent = end ? "There is no undo. With a keyboard, tab to End session and press Space." : !name
      ? "Start with a letter. Use up to 32 letters, digits, hyphens or underscores."
      : error ? "" : `Rename ${t.session} to ${name} on ${t.machine}.`;
    el("manage-error").textContent = error;
    input.setAttribute("aria-invalid", String(!!error));
    confirm.disabled = !name || !!error;
  }

  function ask(action) {
    const t = ctx.current();
    if (dialog.open || document.hidden || !t || unavailable(t)) return;
    if (notice.dataset.state !== "unconfirmed") clearNotice();
    ctx.prepare();
    more.open = false;
    asking = { target: t, stream: t.stream, action };
    const end = action === "end";
    dialog.dataset.action = action;
    el("manage-title").textContent = end ? "End session?" : "Rename session";
    el("manage-session").textContent = t.session;
    el("manage-machine").textContent = t.machine;
    el("manage-effect").textContent = end
      ? "This stops all tabs and running commands in this session for everyone. Unsaved work may be lost. To leave it running, cancel and choose " + (t.roomTab ? "Detach." : "Switch session.")
      : "Running commands continue under the new name. You and other viewers will need to open the renamed session again.";
    el("manage-label").textContent = end ? "Type " + t.session + " to confirm" : "New session name";
    confirm.textContent = end ? "End session" : "Rename session";
    input.value = "";
    confirm.disabled = true;
    dialog.showModal();
    update();
    if (!end) input.focus();
  }
  el("term-rename").onclick = () => ask("rename");
  el("term-end").onclick = () => ask("end");
  el("manage-cancel").onclick = dismiss;
  dialog.oncancel = event => { event.preventDefault(); dismiss(); };
  dialog.onkeydown = event => {
    if (event.key === "Enter" && (event.target === input || (event.target === confirm && asking?.action === "end"))) event.preventDefault();
  };
  input.oninput = update;

  function finish(state, text) {
    clearTimeout(pending.timer);
    pending = null;
    tell(state, text);
    ctx.redraw();
    if (state === "unconfirmed") ctx.refreshList();
  }

  function uncertain() {
    const { session, machine } = pending.sent;
    finish("unconfirmed", `Change to ${session} on ${machine} not confirmed. It may have happened. Check the computer and refresh the list before doing anything else.`);
  }

  confirm.onclick = () => {
    update();
    if (!dialog.open || confirm.disabled || pending) return;
    const { action, target } = asking, { machine, session, identity: grant } = target;
    const sent = { request: requestId(), machine, ...grant, action, session };
    if (action === "rename") sent.new_name = input.value;
    dismiss();
    pending = { sent, timer: setTimeout(uncertain, 30000) };
    tell("pending", `Waiting for ${machine} to confirm ${action === "end" ? "ending " + session : "renaming " + session + " to " + sent.new_name}…`);
    ctx.detach();
    notice.focus({ preventScroll: true });
    if (!ctx.send("term_manage", { ...sent, confirm: { session, manage_id: grant.manage_id } })) {
      finish("failed", "Offline. Nothing was sent. Check the session list when Tether reconnects.");
    }
  };

  function result(type, p) {
    const sent = pending?.sent;
    if (!sent || p.request !== sent.request || p.machine !== sent.machine) return;
    if (type === "term_manage_failed") {
      if (p.code === "unconfirmed" && !p.message) return uncertain();
      return finish(p.code === "unconfirmed" ? "unconfirmed" : "failed", `${sent.session} on ${sent.machine}. ${p.message || "The change was refused."}`);
    }
    if (Object.keys(p).length !== Object.keys(sent).length || Object.keys(sent).some(k => p[k] !== sent[k])) return;
    // The server sends a fresh list first. Never infer the new identity
    // from the proposed name or accept success on a replacement connection.
    const m = ctx.host(sent.machine);
    if (!offersManagement(m) || m.generation !== sent.generation || !complete(m)
      || m.sessions.some(s => s.manage_id === sent.manage_id || (!s.exited && sameName(s.name, sent.session)))
      || (sent.new_name && !identity(m, sent.new_name))) return;
    finish("success", sent.new_name
      ? `Renamed ${sent.session} to ${sent.new_name} on ${sent.machine}. Open the new name in Terminals to view it.`
      : `Ended ${sent.session} on ${sent.machine}.`);
  }

  return {
    update, result, busy: () => !!pending, confirming: () => !!asking,
    changing(machine, name) {
      const p = pending?.sent;
      return !!p && p.machine === machine && (p.session === name || p.new_name === name);
    },
    machinesChanged() {
      if (!pending) return;
      const { machine, generation, session, manage_id } = pending.sent;
      const m = ctx.host(machine);
      if (m?.generation !== generation || m.sessions.some(s => s.name === session && !s.exited && s.manage_id !== manage_id)) uncertain();
    },
    reset() {
      if (pending) uncertain();
      update();
    },
  };
}
