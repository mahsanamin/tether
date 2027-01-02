// The agent chooser: which machine, coding agent and project, and how the agent
// looks. It reads what connectors report and builds one request. It never starts
// anything, and it never moves a choice the user made to something else.
import { liveSessions } from "./room-tabs.js?v=104";
import { el, node, options } from "./dom.js?v=104";
import { createIdentity, needsIdentity, providerMark } from "./identity.js?v=104";

// Keep a command flag such as --project on one line.
const phrase = text => text.split(/(--[a-z-]+)/).map((part, i) => i % 2 ? node("span", part, "flag") : part);

// Same order as the server, so the first card is also the default.
const PROVIDERS = { codex: "Codex", claude: "Claude Code" };
export const providerName = id => PROVIDERS[id] || id;

// ---------- what a machine offers ----------
export const ready = m => !!m && !m.error && !!m.projects?.length && !!m.providers?.length;
const offers = (m, provider) => ready(m) && m.providers.includes(provider);
const transport = m => ({ local: " · local", ssh: " · SSH" }[m.transport] || "");

// Why a machine cannot run any agent, with the fix. Empty when it can.
export function machineReason(m) {
  if (ready(m)) return "";
  if (m.error) return m.error;
  if (!m.projects?.length) return "No project folder is allowed. Restart its connector with --project.";
  return "No coding agent is available there.";
}
// What one provider is on one machine, short enough for a card. A version never
// means it is signed in.
export function providerNote(m, id) {
  const status = m.provider_status?.[id] || {};
  const version = typeof status.version === "string" ? status.version : "";
  if (m.providers?.includes(id)) return version ? "Version " + version : "Available";
  if (!m.provider_status) return `Not offered by ${m.name}.`;
  return {
    disabled: `Turned off on ${m.name}.`,
    no_projects: "Needs an allowed project. Restart the connector with --project.",
    missing_zellij: `Needs Zellij. Install it on ${m.name}.`,
    missing_cli: `Not found on ${m.name}.`,
    unsupported_cli: (version ? `Version ${version}` : "This install") + " is not supported.",
  }[status.code] || `Not confirmed on ${m.name}.`;
}
const INSTALL = { codex: "https://developers.openai.com/codex/cli/", claude: "https://code.claude.com/docs/en/quickstart" };
// What the connector's owner can do about one provider, or null when the note
// already says it. Only reported codes and names are used, never a guess.
export function providerFix(m, id) {
  if (m.providers?.includes(id)) return null;
  const name = providerName(id), code = m.provider_status?.[id]?.code, ssh = m.transport === "ssh";
  if (code === "no_projects" || code === "missing_zellij") return null;
  const paired = !!m.pair_id, account = ssh ? "remote SSH account" : "account that runs tether-term";
  const restart = paired ? "Then restart the SSH manager on the Tether host. This briefly disconnects every paired computer."
    : ssh ? `Restart the SSH connection to ${m.name} from the Tether server.` : `Restart tether-term on ${m.name}.`;
  // Pairing saves its choices on the other computer. Only a new pairing changes them.
  const again = `In Machines, choose Forget for ${m.name} and run the removal command shown there on ${m.name}. Then add it again with the same name, folders and permissions.`;
  const busy = `Wait until ${m.name} is idle. This detaches its open terminals and can interrupt running agents.`;
  if (code === "disabled") {
    // Any later check means the other provider is on the list already. The
    // example keeps it as it is, and is left out when that is not known. Two
    // lists limit a paired computer, so one tool being off says less there.
    const other = Object.keys(PROVIDERS).find(p => p !== id), state = m.provider_status[other]?.code;
    const both = ["available", "missing_cli", "unsupported_cli", "missing_zellij"].includes(state);
    const list = both ? Object.keys(PROVIDERS).join(",") : state === "disabled" && !paired ? id : "";
    const reads = (list ? `, so it reads TETHER_PROVIDERS=${list}` : "") + ". Use commas without spaces.";
    const title = `How to enable ${name} on ${m.name}`;
    if (paired) return { title, steps: [
      `Two lists on ${m.name} can turn this off. Pairing saved one, and the remote SSH account can set another. ${name} must be on both, and Tether cannot see which one leaves it out.`,
      `If the remote SSH account sets TETHER_PROVIDERS for SSH commands, add ${id} there${reads} ${restart}`,
      `If ${name} is still off, the saved list leaves it out. Restarting does not change that list, so pair again. ${busy}`,
      `${again} Run the new setup command in a terminal on ${m.name} where TETHER_PROVIDERS includes ${id}.`,
    ] };
    if (ssh) return { title, steps: [
      `On ${m.name}, find where the remote SSH account sets TETHER_PROVIDERS for SSH commands. Setting it on the Tether server has no effect here.`,
      `Add ${id} to that list${reads}`,
      restart,
    ] };
    return { title, steps: [
      busy,
      `If you start tether-term in a terminal, stop it there and add ${id} to TETHER_PROVIDERS${reads} Then run the same command again.`,
      `If a Mac starts it at login, make that change under EnvironmentVariables in ~/Library/LaunchAgents/com.tether.term.plist. In the Tether checkout, run scripts/tetherctl stop term and then scripts/tetherctl start term. Its restart command does not read the changed file.`,
    ] };
  }
  if (code === "missing_cli") return { title: `How to set up ${name} on ${m.name}`, link: true, steps: [
    `On ${m.name}, install ${name} for the ${account} and sign in.`,
    ...paired ? [
      `Pairing saved the PATH. If ${name} is in a folder on it, that is enough. ${restart}`,
      `If ${name} is still not found, pair again. ${busy}`,
      `${again} Run the new setup command in a terminal on ${m.name} that can find ${name}.`,
    ] : [`Check that its folder is on the PATH ` + (ssh ? "that account uses for SSH commands." : "tether-term starts with."), restart],
  ] };
  if (code === "unsupported_cli") return { title: `How to update ${name} on ${m.name}`, link: true, steps: [
    `On ${m.name}, update the official ${name} CLI for the ${account}. Custom wrappers are not supported.`,
    restart,
  ] };
  return { title: `What to check for ${name} on ${m.name}`, link: true, steps: [
    `It may be missing, turned off or not recognized. On ${m.name}, check that ${name} is installed for the ${account}.`,
    `If TETHER_PROVIDERS is set there, check that it includes ${id}.` + (paired ? " Pairing also saved a list, which only pairing again can change." : ""),
    "Update Tether there if it is older than this server. " + restart,
  ] };
}
// The same steps behind a closed disclosure, or null. It only explains.
export function providerHelp(m, id) {
  const fix = providerFix(m, id);
  if (!fix) return null;
  const box = node("details", null, "provider-fix"), list = node("ol");
  const code = text => text.split(/(TETHER_PROVIDERS(?:=[a-z,]+)?|~\/Library\/[\w/.]+plist|scripts\/tetherctl (?:stop|start) term|EnvironmentVariables|tether-term)/).map((part, i) => i % 2 ? node("code", part) : part);
  box.dataset.key = JSON.stringify([m.name, id]);
  list.append(...fix.steps.map(step => {
    const item = node("li");
    item.append(...code(step));
    return item;
  }));
  box.append(node("summary", fix.title), node("p", `Only the person who runs the connector on ${m.name} can change this.`), list);
  if (fix.link) {
    const link = node("a", `Official ${providerName(id)} install guide`);
    link.href = INSTALL[id];
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    box.append(link);
  }
  return box;
}
// Redraw a box without closing help someone is reading or losing its focus.
export function keepHelp(box, items) {
  const all = () => [...box.querySelectorAll(".provider-fix")];
  const open = all().filter(d => d.open).map(d => d.dataset.key);
  const active = all().find(d => d.contains(document.activeElement));
  const focused = active?.dataset.key, onLink = document.activeElement?.tagName === "A";
  box.replaceChildren(...items);
  for (const d of all()) {
    d.open = open.includes(d.dataset.key);
    if (d.dataset.key === focused) (onLink && d.querySelector("a") || d.querySelector("summary")).focus({ preventScroll: true });
  }
}
// Why an existing agent cannot run now. The server makes the same checks.
export function agentProblem(a, machines) {
  const m = machines.find(item => item.name === a.machine);
  if (!m) return "Machine offline.";
  if (!m.projects?.includes(a.project)) return "Project unavailable.";
  if (!m.providers?.includes(a.provider)) {
    return "Provider unavailable." + (m.provider_status ? " " + providerName(a.provider) + " · " + providerNote(m, a.provider)
      + (providerFix(m, a.provider) ? " Machines shows what its owner can do." : "") : "");
  }
  if ((a.claude_profile || a.role || a.model?.endsWith("[1m]")) && m.agent_options !== true) {
    return "Update Tether on " + a.machine + " to run this agent with its settings.";
  }
  if (a.claude_profile && !m.claude_profiles?.includes(a.claude_profile)) {
    return "Claude profile " + a.claude_profile + " is not available on " + a.machine + ".";
  }
  return "";
}

// ---------- names and models ----------
// Names compare without case, like the server. "You" is reserved.
export function unique(base, taken, suffix = n => n === 1 ? "" : "-" + n) {
  const used = new Set(["you", ...taken.map(n => n.toLowerCase())]);
  for (let n = 1; ; n++) {
    const end = suffix(n), next = base.slice(0, 32 - end.length) + end;
    if (!used.has(next.toLowerCase())) return next;
  }
}
function copyName(name, taken) {
  const base = name.replace(/[^A-Za-z0-9_-]/g, "") || "agent";
  return unique(base, taken, n => n === 1 ? "-copy" : "-copy-" + n);
}
const NAMES = ["reviewer", "builder", "tester", "researcher", "writer", "planner"];
const ICON_NAMES = {
  bot: "assistant", code: "builder", search: "researcher", shield: "security",
  bug: "debugger", pen: "writer", terminal: "operator", spark: "helper",
  flask: "tester", layers: "architect",
};

// Distinct models already used with a provider, in any room. Never a catalog.
function modelsFor(rooms, provider) {
  const models = rooms.flatMap(r => r.agents)
    .filter(a => a.provider === provider && a.model?.trim()).map(a => a.model.trim());
  return [...new Set(models)].sort();
}
function modelProblem(model, provider) {
  const base = provider === "claude" ? model.replace(/\[1m\]$/, "") : model;
  return !model || (model.length <= 128 && /^[A-Za-z0-9][A-Za-z0-9_.:/-]*$/.test(base)) ? ""
    : "Check the model name. Use the exact name the CLI accepts, without spaces or flags.";
}

// ---------- a select that can be searched when it is long ----------
// The native select stays the control. A search box joins it for long lists and
// only narrows what is listed. The current choice always stays in the list.
// An item can carry more text to search in find.
const LONG = 8;
export function searchable(select, what, placeholder) {
  const box = node("input"), count = node("span", null, "pick-count");
  box.type = "search";
  box.placeholder = "Search " + what;
  box.setAttribute("aria-label", "Search " + what);
  box.autocomplete = "off";
  box.spellcheck = false;
  count.setAttribute("role", "status");
  select.before(box);
  select.after(count);
  let items = [];
  const matches = () => {
    const words = box.value.toLowerCase().split(/\s+/).filter(Boolean);
    return items.filter(i => words.every(w => (i.find || i.label).toLowerCase().includes(w)));
  };
  function draw(value) {
    const hits = matches(), filtering = !!box.value.trim();
    const shown = items.filter(i => !filtering || hits.includes(i) || i.value === value);
    const groups = new Map();
    for (const i of shown) groups.set(i.group || "", [...(groups.get(i.group || "") || []), i]);
    const list = [];
    for (const [label, members] of groups) {
      const made = members.map(i => {
        const o = new Option(i.label, i.value);
        o.disabled = !!i.disabled;
        return o;
      });
      if (!label) list.push(...made);
      else {
        const g = node("optgroup");
        g.label = label;
        g.append(...made);
        list.push(g);
      }
    }
    if (placeholder && items.length > 1 && !filtering) list.unshift(new Option(placeholder, ""));
    select.replaceChildren(...list);
    select.selectedIndex = [...select.options].findIndex(o => o.value === value && !o.disabled);
    // While searching, show the matches in place instead of behind a click.
    select.size = filtering ? Math.min(6, Math.max(2, shown.length)) : 0;
    const total = items.length;
    count.textContent = !filtering ? "" : hits.length ? hits.length + " of " + total + " match" : "No match. Clear the search to see all.";
  }
  function clear() {
    if (!box.value) return;
    box.value = "";
    draw(select.value);
  }
  function first() {
    const hit = matches().find(i => !i.disabled);
    if (hit && hit.value !== select.value) {
      select.value = hit.value;
      select.dispatchEvent(new Event("change", { bubbles: true }));
    }
    return hit;
  }
  box.oninput = e => {
    e.stopPropagation();
    draw(select.value);
  };
  box.onchange = e => e.stopPropagation();
  box.onkeydown = e => {
    if (e.isComposing) return;
    if (e.key === "Enter") {
      e.preventDefault();
      if (!box.value.trim() || !first()) return;
      clear();
      select.focus();
    } else if (e.key === "ArrowDown" && box.value.trim()) {
      e.preventDefault();
      if (first()) select.focus();
    } else if (e.key === "Escape" && box.value) {
      // Clear the search first. A second Escape closes the dialog.
      e.preventDefault();
      clear();
    }
  };
  select.addEventListener("keydown", e => {
    if (!box.value || (e.key !== "Enter" && e.key !== "Escape")) return;
    e.preventDefault();
    clear();
  });
  select.addEventListener("click", () => { if (select.selectedIndex >= 0) clear(); });
  select.parentElement.addEventListener("focusout", e => {
    if (!select.parentElement.contains(e.relatedTarget)) clear();
  });
  return {
    box,
    clear,
    set(next, value) {
      const key = JSON.stringify(next);
      if (key !== select.dataset.key || value !== select.value) {
        items = next;
        select.dataset.key = key;
        // An empty value is a choice of its own when it is listed.
        draw(value);
      }
      box.hidden = items.length <= LONG;
      if (box.hidden && box.value) clear();
    },
  };
}

// ---------- the form ----------
// ctx: rooms() and room() for names, models and history, tabs(field) for
// editing a saved agent, setup() to open Machines, changed() after any change.
export function createChooser(form, ctx) {
  const fields = form.elements;
  const pick = {
    machine: searchable(fields.machine, "machines"),
    project: searchable(fields.project, "workspaces", "Choose a workspace"),
  };
  const pin = ctx.tabs(fields.terminal);
  let machines = [], mode = "", target = null, notice = "", profile = "";
  // Only deliberate choices are kept here. A default may change with the machine.
  let want = {}, last = "", memory = {}, suggested = "", touched = false;
  // The form holds an agent of another room: new history only, no guesses.
  let borrowed = false;

  const machine = () => machines.find(m => m.name === fields.machine.value);
  const provider = () => fields.provider.value;
  const usable = () => machines.filter(ready);
  // One printable line, as the server requires.
  const role = () => fields.role.value.replace(/\s+/g, " ").replace(/\p{C}/gu, "").trim();
  const taken = () => mode === "add" ? [...ctx.room()?.agents || [], ...ctx.room()?.members || []].map(a => a.name) : [];
  // A server without these options would drop them, so it must announce them.
  const supported = () => ctx.identity() || machines.some(m => "agent_options" in m)
    || ctx.rooms().some(r => r.agents.some(a => "start_from" in a));

  const cards = {};
  for (const [id, name] of Object.entries(PROVIDERS)) {
    const card = node("label"), input = node("input"), text = node("span"), note = node("small");
    input.type = "radio";
    input.name = "provider";
    input.value = id;
    input.required = true;
    text.append(node("strong", name), note);
    card.dataset.provider = id;
    card.append(providerMark(id), text, input);
    el("provider-cards").append(card);
    input.onchange = () => {
      want.provider = id;
      swap();
      readOnly("agent");
      settle();
    };
    cards[id] = { card, input, note };
  }
  const appearance = createIdentity(fields, draw);
  const setProvider = value => {
    for (const { input } of Object.values(cards)) input.checked = input.value === value;
  };

  // Model and profile belong to one provider. Switching keeps each one's own.
  function swap() {
    const now = provider();
    if (now && last && now !== last) {
      memory[last] = { model: fields.model.value, profile };
      fields.model.value = memory[now]?.model || "";
      profile = memory[now]?.profile || "";
    }
    if (now) last = now;
  }
  // Write access chosen for one destination never carries over to another.
  function readOnly(what) {
    if (fields.permission.value === "read-only") return;
    fields.permission.value = "read-only";
    el("permission-note").textContent = "Permission is back to Read only because the " + what + " changed.";
    el("permission-note").hidden = false;
  }
  function permissionNote() {
    el("permission-note").textContent = "This agent can edit files in the project.";
    el("permission-note").hidden = fields.permission.value !== "workspace-write";
  }
  // A notice about a missing or changed choice goes once all three are set.
  function settle() {
    if (fields.machine.value && fields.project.value && provider()) notice = "";
    draw();
  }

  function listMachines(value) {
    const known = new Set(machines.map(m => m.name));
    // Machines that agents use but that are not connected stay visible.
    const away = [...new Set(ctx.rooms().flatMap(r => r.agents.map(a => a.machine)))]
      .filter(name => !known.has(name)).sort();
    const good = usable(), rest = machines.filter(m => !ready(m));
    const grouped = !!(rest.length || away.length);
    pick.machine.set([
      ...good.map(m => ({ value: m.name, label: m.name + transport(m), group: grouped ? "Ready" : "" })),
      ...rest.map(m => ({
        value: m.name, group: "Needs setup",
        label: m.name + transport(m) + (m.error ? " · has a problem" : !m.projects?.length ? " · no projects" : " · no agents"),
      })),
      ...away.map(name => ({ value: name, label: name + " · offline", group: "Not connected", disabled: true })),
    ], value);
  }
  function listProjects(value) {
    const m = machine(), projects = m?.projects || [], single = projects.length === 1;
    pick.project.set(projects.map(p => ({ value: p, label: p })), value);
    fields.project.hidden = fields.project.disabled = single;
    const configured = el("configured-workspace"), help = el("workspace-help");
    configured.hidden = !single;
    configured.querySelector("strong").textContent = single ? projects[0] : "";
    // A copied agent's missing workspace still needs an explicit replacement.
    el("use-workspace").hidden = !single || !!value;
    help.hidden = !projects.length;
    const change = m?.pair_id
      ? "When the computer is idle, use Machines to forget it, follow the removal steps and pair it again with the folders you trust."
      : "To change the allowed folders, restart " + (m?.transport === "ssh" ? "tether-ssh" : "tether-term")
        + " with --project NAME=/full/path for each folder.";
    help.querySelector("span").replaceChildren(...phrase(change));
  }

  // Fill project and provider for the selected machine. A choice the user made
  // is kept or left open, and a default is filled in only where there was none.
  function follow(preferred = "") {
    const m = machine(), projects = m?.projects || [], missing = [];
    notice = "";
    // Equal names on different machines can mean unrelated folders. Never
    // use the first item in a list of workspaces as an implicit choice.
    const held = want.provider || provider();
    const wanted = target || want.machine === m?.name ? want.project : "";
    let project = projects.includes(preferred) ? preferred : "";
    if (projects.includes(wanted)) project = wanted;
    else if (projects.length === 1 && !(borrowed && want.project)) project = projects[0];
    else if (projects.length && want.project && !project) missing.push("Workspace " + want.project);
    listProjects(project);
    let next = "";
    if (offers(m, held)) next = held;
    else if (!want.provider) next = ready(m) ? m.providers[0] : "";
    else if (ready(m)) missing.push(providerName(want.provider));
    setProvider(next);
    swap();
    if (missing.length) notice = unavailable(missing, " on " + m.name);
  }
  const unavailable = (missing, where = "") => missing.join(", ") + (missing.length > 1 ? " are" : " is")
    + " not available" + where + ". Choose one to continue.";

  function profiles() {
    const m = machine(), list = m?.agent_options === true ? m.claude_profiles || [] : [];
    const show = provider() === "claude" && (list.length > 0 || !!profile);
    el("profile-field").hidden = !show;
    const pairs = [["", "Default sign-in"], ...list.map(p => [p, p])];
    if (profile && !list.includes(profile)) pairs.push([profile, profile + " (not on " + (m?.name || "this machine") + ")"]);
    const key = JSON.stringify(pairs);
    if (key !== fields.claude_profile.dataset.key) {
      fields.claude_profile.dataset.key = key;
      fields.claude_profile.replaceChildren(...pairs.map(([value, label]) => new Option(label, value)));
    }
    fields.claude_profile.value = profile;
  }

  // Where an unavailable provider can be used instead. Only a click switches.
  let helpKey;
  function providers() {
    const m = machine(), rows = [];
    for (const [id, { card, input, note }] of Object.entries(cards)) {
      const ok = offers(m, id);
      input.disabled = !ok;
      card.toggleAttribute("data-off", !ok);
      note.replaceChildren(...phrase(m ? providerNote(m, id) : "Choose a machine first."));
      if (!ok) rows.push([id, usable().filter(o => o !== m && offers(o, id)).map(o => o.name)]);
    }
    const key = JSON.stringify([m?.name, m?.transport, m?.pair_id, m?.provider_status, rows]);
    if (key === helpKey) return;
    helpKey = key;
    const elsewhere = rows.filter(([, names]) => m || names.length).map(([id, names]) => {
      const row = node("div"), act = (text, click) => {
        const b = node("button", text);
        b.type = "button";
        b.onclick = click;
        row.append(b);
      };
      row.append(node("span", names.length ? providerName(id) + " is available on"
        : "No connected machine offers " + providerName(id) + "."));
      for (const name of names.slice(0, 3)) {
        act("Use " + name, () => {
          want.provider = id;
          fields.machine.value = name;
          pick.machine.clear();
          listMachines(name);
          moved();
          cards[id].input.focus();
        });
      }
      if (names.length > 3) row.append(node("span", "and " + (names.length - 3) + " more in the machine list."));
      if (!names.length) act("Open Machines", ctx.setup);
      return row;
    });
    keepHelp(el("provider-help"), [...elsewhere, ...rows.map(([id]) => m && providerHelp(m, id)).filter(Boolean)]);
  }

  const excerpt = m => m.author + ": " + m.text.replace(/\s+/g, " ").trim();
  const cut = (text, n) => text.length > n ? text.slice(0, n - 1).trimEnd() + "…" : text;
  let historyKey;
  function startFrom() {
    const messages = mode === "add" ? ctx.room()?.messages || [] : [];
    const show = supported() && messages.length > 0;
    el("history-field").hidden = !show;
    fields.start_from.disabled = !show;
    if (!show) return;
    const value = fields.start_from.value || "recent";
    const recent = messages.slice(-12);
    // A picked message stays listed while the room keeps it.
    const kept = messages.find(m => m.id === value);
    const list = kept && !recent.includes(kept) ? [kept, ...recent] : recent;
    const gone = !kept && !["recent", "latest"].includes(value);
    const key = JSON.stringify([gone && value, list.map(m => m.id)]);
    if (key !== historyKey) {
      historyKey = key;
      const group = node("optgroup");
      group.label = "Start at a message";
      group.append(...list.map(m => new Option(cut(excerpt(m), 70), m.id)).reverse());
      if (gone) group.prepend(new Option("A message no longer in this room", value));
      fields.start_from.replaceChildren(new Option("Recent messages", "recent"),
        new Option("Only messages after it joins", "latest"), group);
      fields.start_from.value = value;
    }
    const n = kept ? Math.min(12, messages.length - messages.indexOf(kept)) : 0;
    el("history-note").textContent = value === "latest" ? "It is not sent anything written before you add it."
      : kept ? "Starts at “" + cut(excerpt(kept), 140) + "” (" + (n === 1 ? "the newest message" : n + " messages so far") + "). At most the latest 12 are sent."
      : gone ? "" : "Up to 12 recent messages go with each message you send it.";
  }

  function models() {
    const known = modelsFor(ctx.rooms(), provider()), box = el("model-choices"), key = JSON.stringify(known);
    fields.model.placeholder = provider() ? providerName(provider()) + " default" : "Default";
    if (key !== box.dataset.key) {
      box.dataset.key = key;
      el("model-list").replaceChildren(...known.map(m => new Option(m)));
      box.replaceChildren(...["", ...known.slice(0, 4)].map(m => {
        const b = node("button", m || "Default");
        b.type = "button";
        b.value = m;
        b.onclick = () => {
          fields.model.value = m;
          draw();
        };
        return b;
      }));
    }
    for (const b of box.children) b.setAttribute("aria-pressed", String(b.value === fields.model.value.trim()));
  }
  function appearanceChanges() {
    const before = mode === "edit" || mode === "appearance" ? target : null, data = {};
    for (const key of ["icon", "color"]) {
      if (fields[key].value !== (before?.[key] || "")) data[key] = fields[key].value;
    }
    return data;
  }
  function identity() {
    const m = mode === "edit" ? machines.find(item => item.name === target.machine) : machine();
    el("icon-field").hidden = !supported() && !fields.icon.value;
    const name = mode === "edit" ? target.name : fields.name.value.trim();
    const id = mode === "edit" ? target.provider : provider() || want.provider;
    appearance.draw({ name, provider: id }, ctx.identity(), m?.agent_options === true);
    // Role text needs the connector too. Keep what was typed and say so.
    const off = !!m && m.agent_options !== true;
    fields.role.disabled = off && !fields.role.value;
    el("role-note").textContent = off ? "Update Tether on " + m.name + " to give agents a role."
      : "Sent as background when you message this agent. Grants no access.";
  }
  function names() {
    const value = fields.name.value.trim();
    const used = taken().some(n => n.toLowerCase() === value.toLowerCase());
    // A name the user typed is left alone, unless it is already used.
    el("suggest-name").hidden = !!value && value !== suggested && !used;
    el("name-note").textContent = value && used ? "Already used in this room." : "";
  }
  function summary() {
    const set = [fields.model.value.trim(), !fields.start_from.disabled && fields.start_from.value !== "recent" && "history"].filter(Boolean);
    const labels = ["Model", !fields.start_from.disabled && "history"];
    el("more-summary").textContent = set.length ? set.join(" · ") : labels.filter(Boolean).join(", ");
  }
  const destination = el("agent-destination");
  let host, session, sessionMissing;
  function destinations() {
    const editing = mode === "edit";
    const m = editing ? machines.find(item => item.name === target.machine) : machine();
    const preferred = ctx.tabSession();
    const enabled = m?.agent_tabs === true;
    const saved = editing && target.zellij_session;
    if (host !== m?.name) {
      host = m?.name;
      session = editing ? saved || "" : enabled && preferred?.machine === host ? preferred.session : "";
    }
    const names = enabled ? liveSessions(m, ctx.isProgress)
      .filter(s => s.session_tabs?.length && s.tabs?.length < 50).map(s => s.name)
      .filter(name => /^[A-Za-z0-9._][A-Za-z0-9._-]{0,127}$/.test(name)
        && ![".", "..", "help", "options", "web_server_bus"].includes(name)
        && m.sessions.filter(s => s.name === name).length === 1) : [];
    sessionMissing = !!session && !names.includes(session);
    const choices = names.map(name => [name, name]);
    if (sessionMissing) choices.push([session, session + " (unavailable)"]);
    choices.push(["", "Temporary session per message"]);
    const key = JSON.stringify(choices);
    if (destination.dataset.choices !== key) {
      options(destination, choices, session);
      destination.dataset.choices = key;
    }
    destination.value = session;
    const box = el("destination-field");
    box.hidden = !(enabled || session || saved) || !!(editing && target.terminal && !saved);
    el("destination-note").textContent = sessionMissing ? "Reconnect this session or choose another."
      : session && saved === session && target.tab ? "Progress tab · " + target.tab.name
      : session ? "New progress tab · " + (editing ? target.name : fields.name.value.trim() || "Agent name") + ". Anyone in this session can see the output."
      : names.length ? "Choose a session to keep a dedicated progress tab." : "No live Zellij sessions on this machine.";
    if (!editing) el("agent-kind-note").hidden = !box.hidden || el("agent-fields").hidden;
  }
  destination.onchange = () => {
    touched = true;
    session = destination.value;
    if (mode !== "edit") readOnly("Zellij session");
    draw();
  };
  function draw() {
    if (mode === "appearance") {
      appearance.draw({ name: target.name, provider: target.provider }, true, false);
      ctx.changed();
      return;
    }
    destinations();
    if (mode === "edit") pin.refresh();
    else {
      const m = machine();
      el("agent-machine-note").hidden = !m || ready(m);
      el("agent-machine-reason").replaceChildren(...phrase(m ? machineReason(m) : ""));
      providers();
      profiles();
      models();
      names();
      startFrom();
      summary();
    }
    identity();
    ctx.changed();
  }

  function moved() {
    touched = true;
    const r = mode === "add" && !target && ctx.room();
    follow(r?.machine === fields.machine.value ? r.project : "");
    readOnly("machine");
    draw();
  }
  fields.machine.onchange = moved;
  fields.project.onchange = () => {
    touched = true;
    want.machine = fields.machine.value;
    want.project = fields.project.value;
    el("use-workspace").hidden = true;
    readOnly("project");
    settle();
  };
  el("use-workspace").onclick = () => {
    if (machine()?.projects?.length !== 1) return;
    fields.project.value = machine().projects[0];
    fields.project.dispatchEvent(new Event("change", { bubbles: true }));
  };
  fields.claude_profile.onchange = () => {
    profile = fields.claude_profile.value;
    readOnly("profile");
    draw();
  };
  fields.permission.onchange = permissionNote;
  fields.terminal.onchange = fields.start_from.onchange = fields.model.oninput = fields.role.oninput = draw;
  fields.name.oninput = draw;
  function suggestName() {
    const value = fields.name.value.trim(), icon = fields.icon.value;
    let base = ICON_NAMES[icon];
    if (value && value !== suggested) base = value.replace(/[^A-Za-z0-9_-]/g, "") || "agent";
    else if (!base) {
      const free = NAMES.filter(n => unique(n, taken()) === n);
      base = free[(free.indexOf(value) + 1) % (free.length || 1)] || NAMES[0];
    }
    fields.name.value = suggested = unique(base, taken());
    draw();
  }
  el("suggest-name").onclick = () => {
    suggestName();
    fields.name.focus();
  };
  el("open-machines").onclick = ctx.setup;

  function lose() {
    listMachines("");
    listProjects("");
    setProvider("");
    if (mode === "create") readOnly("machine");
    notice = "Machine availability changed. Select a machine again.";
  }
  // Fill the form from an agent. A machine, project or provider that is not
  // available now stays unselected, and the message line names it.
  function copy(source) {
    const missing = [], m = machines.find(item => item.name === source.machine);
    want = { project: source.project, provider: source.provider };
    last = source.provider;
    listMachines(m ? m.name : "");
    listProjects(m?.projects?.includes(source.project) ? source.project : "");
    setProvider(offers(m, source.provider) ? source.provider : "");
    if (!m) missing.push("Machine " + source.machine);
    else if (ready(m)) {
      if (!fields.project.value) missing.push("Workspace " + source.project);
      if (!provider()) missing.push("Provider " + providerName(source.provider));
    }
    if (missing.length) notice = unavailable(missing);
    fields.name.value = borrowed ? unique(source.name, taken()) : copyName(source.name, taken());
    fields.model.value = source.model || "";
    fields.permission.value = !borrowed && source.permission === "workspace-write" ? "workspace-write" : "read-only";
    fields.role.value = source.role || "";
    profile = source.claude_profile || "";
    // A start message the room no longer keeps means everything left is newer.
    const start = borrowed ? "latest" : source.start_from || "recent";
    if (start === "latest" || ctx.room().messages.some(item => item.id === start)) {
      fields.start_from.replaceChildren(new Option(start, start));
    }
    el("more-fields").open = !!source.model || fields.start_from.value !== "" && fields.start_from.value !== "recent";
  }

  return {
    ready: usable,
    // Call after form.reset(). mode is "create", "add" or "edit". An agent of
    // another room (away) starts read only, with new messages only.
    open(next, agent, away = false) {
      mode = next;
      host = null;
      (mode === "edit" ? el("identity-fields") : el("provider-field")).before(el("destination-field"));
      borrowed = away;
      target = agent || null;
      notice = profile = last = suggested = "";
      want = {};
      memory = {};
      touched = !!agent;
      helpKey = historyKey = undefined;
      for (const p of Object.values(pick)) p.clear();
      fields.start_from.replaceChildren();
      el("more-fields").open = false;
      el("workspace-help").open = false;
      fields.terminal.disabled = mode !== "edit";
      appearance.open(agent, ctx.identity());
      if (mode === "appearance") {
        el("icon-field").hidden = false;
        el("destination-field").hidden = true;
        draw();
        return;
      }
      if (mode === "edit") {
        fields.role.value = agent.role || "";
        const host = agent.machine, preferred = ctx.tabSession();
        pin.open({
          host, allowNone: true,
          session: preferred?.machine === host ? preferred : null,
          target: agent.terminal ? { machine: host, session: agent.terminal, tab: agent.tab } : null,
        });
      } else if (agent) copy(agent);
      else {
        listMachines(usable()[0]?.name || "");
        follow();
      }
      permissionNote();
      draw();
    },
    close() { mode = ""; el("destination-field").hidden = true; },
    defaultName() {
      if (!fields.name.value && !suggested) suggestName();
    },
    // Start from a room's default machine and project. It never replaces a
    // choice made here, and permission stays Read only.
    prefer(name, project) {
      const m = machines.find(item => item.name === name);
      if (!mode || touched) return;
      if (!ready(m)) {
        // Do not silently substitute another computer for a room's tab.
        if (mode === "add" && ctx.tabSession()) {
          listMachines(m ? name : "");
          follow();
          if (!m) notice = "Machine " + name + " is offline. Connect it or choose another machine.";
          draw();
        }
        return;
      }
      if (fields.machine.value !== name) {
        listMachines(name);
        readOnly("machine");
      }
      const before = fields.project.value;
      follow(project);
      if (fields.project.value !== before) readOnly("project");
      draw();
    },
    // New machine list. A machine, project or provider that leaves is never
    // replaced. With nothing ready before, the first one is only a default.
    machines(next) {
      const before = usable().length;
      machines = next;
      if (!mode) return;
      if (mode !== "edit" && mode !== "appearance") {
        const name = fields.machine.value, project = fields.project.value, chosen = provider(), m = machine();
        if (!name) {
          listMachines(!before && !notice ? usable()[0]?.name || "" : "");
          if (fields.machine.value) follow();
        } else if (!m || (project && !m.projects?.includes(project)) || (chosen && !offers(m, chosen))) lose();
        else {
          listMachines(name);
          if (!project && !chosen && ready(machine()) && !notice) follow();
          else listProjects(project);
        }
      }
      draw();
    },
    // Copy a suggested name and agent into an open Add form, on request. The
    // rest stays as chosen here. Returns what could not be used.
    suggest(name, id) {
      if (mode !== "add") return "";
      touched = true;
      fields.name.value = name;
      const ok = offers(machine(), id);
      if (ok && provider() !== id) {
        want.provider = id;
        setProvider(id);
        swap();
        readOnly("agent");
      }
      settle();
      return ok ? "" : providerName(id) + " is not available on this machine.";
    },
    // Room data changed: names, history and sessions in the form follow it.
    refresh() { if (mode) draw(); },
    appearanceChanges,
    hasDestination: () => !el("destination-field").hidden,
    notice: () => notice,
    // What stops this form from being saved, or an empty string.
    problem() {
      if (sessionMissing && (mode !== "edit" || session !== target.zellij_session)) return "Choose an available Zellij session.";
      if (!ctx.identity() && needsIdentity(appearanceChanges())) {
        return "This server cannot save the new color or icon. Restore the previous choices or update Tether.";
      }
      const text = role();
      if (mode === "edit") {
        const m = machines.find(item => item.name === target.machine);
        const invalid = pin.changed() ? pin.problem() : "";
        if (!text || text === (target.role || "")) return invalid;
        return !m ? target.machine + " is offline. Connect it before you change the role."
          : m.agent_options !== true ? "Update Tether on " + m.name + " to give agents a role." : invalid;
      }
      const m = machine(), model = fields.model.value.trim();
      if (!m) return "Choose a machine for this agent.";
      if (!ready(m)) return m.name + " is not ready for agents. Set it up or choose another machine.";
      if (!m.projects.includes(fields.project.value)) return "Choose a workspace for this agent.";
      if (text && m.agent_options !== true) return "Update Tether on " + m.name + " to use a role, or clear it.";
      if (provider() === "claude" && profile && !(m.agent_options === true && m.claude_profiles?.includes(profile))) {
        return "Claude profile " + profile + " is not available on " + m.name + ". Choose another profile.";
      }
      const wrong = modelProblem(model, provider());
      if (wrong) return wrong;
      if (provider() === "claude" && model.endsWith("[1m]") && m.agent_options !== true) {
        return "Update Tether on " + m.name + " to use a [1m] model.";
      }
      const start = fields.start_from.disabled ? "recent" : fields.start_from.value;
      if (!["recent", "latest"].includes(start) && !ctx.room()?.messages.some(item => item.id === start)) {
        return "The starting message is no longer in this room. Choose another.";
      }
      return "";
    },
    nameProblem() {
      const name = fields.name.value.trim().toLowerCase();
      return name === "you" || taken().some(n => n.toLowerCase() === name) ? "Choose a unique agent name." : "";
    },
    // The request fields. Options stay out unless they are set, so an older
    // server or connector gets exactly what it got before.
    agent() {
      const data = {
        name: fields.name.value, machine: fields.machine.value, project: fields.project.value,
        provider: provider(), model: fields.model.value.trim(), permission: fields.permission.value,
      };
      if (session) data.zellij_session = session;
      const text = role(), m = machine();
      if (m?.agent_options === true) {
        if (text) data.role = text;
        if (data.provider === "claude" && profile) data.claude_profile = profile;
      }
      if (supported()) {
        Object.assign(data, appearanceChanges());
        if (!fields.start_from.disabled && fields.start_from.value !== "recent") data.start_from = fields.start_from.value;
        // Said even in an empty room, where the form has no history to choose.
        else if (borrowed && fields.start_from.disabled) data.start_from = "latest";
      }
      return data;
    },
    // Only what was edited, or null.
    changes() {
      const text = role(), data = appearanceChanges();
      if (text !== (target.role || "")) data.role = text;
      if (session !== (target.zellij_session || "")) data.zellij_session = session;
      else if (pin.changed()) Object.assign(data, pin.pin());
      return Object.keys(data).length ? data : null;
    },
    supported,
  };
}
