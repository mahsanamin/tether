// Only public names and capabilities go through the owner socket. Paths are
// shell-quoted by the setup form and appear only in the target command.
import { button, el, node } from "./dom.js?v=104";
import { copyText, itemKey, itemLink } from "./links.js?v=104";
import { requestId } from "./management.js?v=104";

// Direct, manual SSH and paired installs must use the same reviewed connector.
export const CONNECTOR_ARCHIVE = "https://github.com/mahsanamin/tether/archive/422ed1bbf83bea5f981a15bb9cfa2688ab268702.zip";
const idOK = id => typeof id === "string" && /^[0-9a-f]{32}$/.test(id);
const keyOK = key => typeof key === "string" && /^ssh-ed25519 [A-Za-z0-9+/]{68}$/.test(key)
  && atob(key.slice(12)).startsWith("\0\0\0\x0bssh-ed25519\0\0\0 ");
const tool = id => '"$HOME/.tether-pair-' + id + '/bin/tether-pair"';

export function hostProblem(value) {
  const invalid = "Enter a host name or IP address without a login, port or options.";
  if (!value || value.length > 253) return invalid;
  if (value.includes(":")) {
    if (!/^[0-9a-f:.]+$/i.test(value)) return invalid;
    try { new URL("https://[" + value + "]"); } catch { return invalid; }
  } else if (/^[\d.]+$/.test(value)) {
    const parts = value.split(".");
    if (parts.length !== 4 || parts.some(p => String(Number(p)) !== p || Number(p) > 255)) return invalid;
  } else if (value.split(".").some(p => !/^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/i.test(p))) return invalid;
  return "";
}

const failures = {
  disabled: "The SSH manager is offline. Try again once it reconnects.",
  invalid: "Check the name, address, permissions and pairing result.",
  duplicate: "This name or address is in use. Check Machines for a saved setup or choose another computer.",
  busy: "Another setup change is in progress. Wait for it to finish.",
  limit: "You can save 32 computers. Forget an unused setup first.",
  storage: "The SSH manager could not save this change. Check its private folder and OpenSSH installation.",
  stale: "This setup has changed. Check the current entry in Machines.",
  unconfirmed: "Change not confirmed. Check Machines before trying again.",
};

const states = {
  pending: ["Setup started", "Waiting for the tether1 line from the other computer."],
  connecting: ["Connecting", "Waiting for the SSH connector…"],
  offline: ["Offline", "Retrying automatically. Check the address, VPN, SSH server and port."],
  denied: ["Access refused", "Check the account and its SSH grant. Tether will retry."],
  host_key: ["Host key mismatch", "Connection blocked. Verify the computer before forgetting it and pairing again."],
  mismatch: ["Setup mismatch", "Check the remote connector, allowed folders and permissions. Tether will retry."],
  taken: ["Name in use", "Another connector has this name. Tether will retry without disconnecting it."],
  storage: ["Key unavailable", "Check the SSH manager’s private files and permissions."],
  stopped: ["Offline", "The SSH manager is offline. Saved connections will resume when it returns."],
  online: ["Online", ""],
};

export function createPairing({ send, navigate, resume }) {
  const dialog = el("pair-forget"), confirm = el("pair-confirm"), input = el("pair-result");
  const intro = el("machines-intro").textContent;
  const manual = el("manual-description").textContent;
  let enabled = false, rows = [], pending = null, removing = null;
  const find = id => rows.find(row => row.id === id);
  const match = (row, m) => m?.pair_id === row.id && m.name === row.machine && m.transport === "ssh";
  function status(row, m) {
    if (!enabled) return "stopped";
    if (m && !match(row, m)) return "taken";
    if (row.status !== "online") return row.status;
    return match(row, m) && m.reported ? "online" : "connecting";
  }

  function call(type, payload) {
    return new Promise((resolve, reject) => {
      const request = requestId();
      if (!enabled || pending || !send(type, { request, ...payload })) {
        reject(new Error(pending ? failures.busy : failures.disabled));
        return;
      }
      pending = { request, id: payload.id, resolve, reject };
    });
  }

  function state(next) {
    enabled = next?.enabled === true;
    rows = (next?.machines || []).filter(row => idOK(row.id) && Object.hasOwn(states, row.status));
    const label = enabled ? "Add computer" : "Connect a computer";
    for (const id of ["connect-machine", "connect-from-rooms", "setup-title"]) el(id).textContent = label;
    el("machines-intro").textContent = enabled
      ? "Pair a computer once. Tether reconnects over SSH whenever it’s available." : intro;
    el("direct-title").textContent = enabled ? "Direct · Temporary" : "Directly";
    el("manual-title").textContent = enabled ? "Manual SSH · Temporary" : "Connect over SSH";
    el("manual-description").textContent = enabled ? "Use your SSH setup and leave a bridge running on the Tether host." : manual;
    const choice = el("pair-choice");
    if (enabled && choice.previousElementSibling) choice.parentElement.prepend(choice);
    choice.parentElement.classList.toggle("has-pairing", enabled);
    el("pair-choice").hidden = !enabled && !el("pair-mode").checked;
    el("pair-mode").disabled = !enabled;
    el("pair-connect").disabled = !enabled;
    if (dialog.open) confirm.disabled = !enabled || !find(removing?.id) || !!pending;
    if (!enabled && pending) {
      pending.reject(new Error(failures.unconfirmed));
      pending = null;
    }
  }
  function frame(type, p) {
    if (type === "pair_state") return state(p);
    if (!pending || pending.request !== p.request) return;
    const item = pending;
    pending = null;
    if (type === "pair_ready" && !item.id && idOK(p.id) && keyOK(p.key)
        || type === "pair_ack" && item.id && p.id === item.id) item.resolve(p);
    else item.reject(new Error(failures[p.code] || failures.unconfirmed));
  }

  async function prepare(draft, host, port) {
    const { id, key } = await call("pair_prepare", {
      machine: draft.name, host, port, projects: draft.projects, claude_profiles: draft.profiles,
      create: draft.create, manage: draft.manage,
    });
    const row = find(id);
    if (row?.status !== "pending" || row.machine !== draft.name || row.host !== host || row.port !== port) {
      throw Error(failures.stale);
    }
    const root = "$HOME/.tether-pair-" + id;
    draft.id = id;
    // Only uv needs the private bin directory on PATH. The grant saves the original PATH.
    return 'zellij --version && UV_TOOL_DIR="' + root + '/tools" UV_TOOL_BIN_DIR="' + root + '/bin" ' +
      'PATH="' + root + '/bin:$PATH" ' +
      "uv tool install --no-config --python 3.12 '" + CONNECTOR_ARCHIVE + "' && " + tool(id) +
      " grant --id " + id + " --key '" + key + "' " + draft.args;
  }
  async function connect(id) {
    const result = input.value.trim();
    const parts = /^tether1 ([a-f0-9]{32}) ([A-Za-z0-9_][A-Za-z0-9._-]{0,63}) (ssh-ed25519 \S+)$/.exec(result);
    if (!parts || !keyOK(parts[3]) || parts[2] === "root") throw Error("Paste just the full tether1 line from the other computer.");
    if (parts[1] !== id) throw Error("That result belongs to a different setup. Check which command you ran.");
    if (find(id)?.status !== "pending") throw Error(failures.stale);
    await call("pair_connect", { id, result });
  }

  function ask(row) {
    removing = row;
    el("pair-forget-title").textContent = "Forget " + row.machine + "?";
    el("pair-consequences").textContent = "This stops automatic connections and deletes the dedicated key here. Active terminals will detach and agent runs may be interrupted.";
    el("pair-revoke-help").textContent = "Also remove the grant on " + row.machine + ". Run this there as the user who set it up.";
    el("pair-revoke").textContent = tool(row.id) + " revoke --id " + row.id;
    el("pair-marker").textContent = "If the tool is gone, remove only the line ending in tether-pair-" + row.id + " from ~/.ssh/authorized_keys.";
    el("pair-forget-error").textContent = "";
    el("copy-revoke").textContent = "Copy removal command";
    el("pair-cancel").textContent = "Cancel";
    confirm.disabled = !enabled;
    confirm.hidden = false;
    dialog.showModal();
  }
  el("copy-revoke").onclick = async () => {
    const code = el("pair-revoke");
    if (await copyText(code.textContent)) el("copy-revoke").textContent = "Copied";
    else window.getSelection().selectAllChildren(code);
  };
  el("pair-cancel").onclick = () => dialog.close();
  confirm.onclick = async () => {
    const row = removing;
    confirm.disabled = true;
    try {
      await call("pair_forget", { id: row.id, machine: row.machine });
      if (row !== removing) return;
      el("pair-forget-title").textContent = row.machine + " forgotten";
      el("pair-consequences").textContent = "Automatic connections stopped. The remote grant stays until you remove it there.";
      confirm.hidden = true;
      el("pair-cancel").textContent = "Done";
      el("pair-cancel").focus();
    } catch (e) {
      if (row !== removing) return;
      el("pair-forget-error").textContent = e.message;
      confirm.disabled = !enabled || !find(row.id);
    }
  };

  function cards(machines, cardFor) {
    function link(card, name, pair) {
      const machine = itemKey("machine", name, pair);
      card.dataset.machine = machine;
      const label = card.querySelector("strong");
      label.append(itemLink({ view: "machines", machine }, name));
      return card;
    }
    const paired = rows.map(row => {
      const machine = machines.find(m => m.name === row.machine);
      const code = status(row, machine), [label, help] = states[code];
      const live = match(row, machine);
      const card = live ? cardFor(machine) : node("article", null, "room-card");
      const header = node("div", null, "room-row");
      header.append(live ? card.firstElementChild : node("strong", row.machine),
        node("span", label, "state" + (code === "online" ? " idle" : "")));
      const target = row.host + (row.port === 22 ? "" : " · port " + row.port);
      card.prepend(header, node("small", "Paired SSH · " + target));
      if (help) card.append(node("div", help, "pair-info"));
      const actions = node("div", null, "actions");
      if (code === "pending") actions.append(button("Finish setup", () => resume(row), "primary"));
      const forget = button("Forget…", () => ask(row));
      forget.setAttribute("aria-label", "Forget " + row.machine);
      actions.append(forget);
      card.append(actions);
      return link(card, row.machine, row.id);
    });
    return [...paired, ...machines.filter(m => !rows.some(row => match(row, m)))
      .map(m => link(cardFor(m), m.name, m.pair_id))];
  }

  el("term-paired").onclick = () => navigate("machines");
  function terminals(machines) {
    const missing = rows.filter(row => !machines.some(m => match(row, m)));
    const link = el("term-paired");
    link.hidden = !missing.length;
    link.textContent = missing.length ? missing.slice(0, 3).map(row => row.machine + " · " +
      states[status(row, machines.find(m => m.name === row.machine))][0]).join(", ") +
      (missing.length > 3 ? " and " + (missing.length - 3) + " more" : "") + " · View in Machines" : "";
  }

  function progress(draft, machine) {
    const row = find(draft.id);
    if (!row) return ["issue", "This setup is no longer saved. Close it and check Machines."];
    const code = status(row, machine);
    if (code === "online") {
      if (!draft.resumed) return null;
      if (machine.error) return ["issue", row.machine + " connected. " + machine.error];
      return ["ready", row.machine + " connected. Check its access in Machines."];
    }
    const [label, help] = states[code];
    return [code === "connecting" || code === "pending" ? "waiting" : "issue", label + ". " + help];
  }
  return { enabled: () => enabled, state, frame, prepare, connect, cards, terminals, progress,
    awaiting: id => find(id)?.status === "pending",
    reset: () => state({ enabled: false, machines: rows }) };
}
