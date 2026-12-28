// New room: what it is for, where it works, who joins, and a review of what
// will be saved. Selecting or reviewing a session never sends an invitation.
import { providerName, unique } from "./agents.js?v=84";
import { el, linkProblem, node, options } from "./dom.js?v=84";
import { colorLabel } from "./identity.js?v=84";
import { createSessionCatalog } from "./session-catalog.js?v=84";

export const PURPOSES = { general: "Room", task: "Task", research: "Research", live: "Running session" };
export const briefName = purpose => ({ task: "Task", research: "Question" }[purpose] || "Brief");

// A default Zellij label like "Tab #1" says less than the session name.
export function liveNames(t, taken = []) {
  const title = /^Tab\s*#?\d+$/i.test(t.tab.name) ? t.session : t.tab.name;
  const clean = text => text.replace(/[^a-zA-Z0-9_-]+/g, "-").replace(/^-+|-+$/g, "");
  return { title, name: unique(clean(t.tab.name) || clean(t.session) || "terminal", taken) };
}

export function terminalAgent(t, name) {
  return { kind: "terminal", name, machine: t.machine, terminal: t.session, tab: t.tab };
}

// A default machine and project pair. It is only a suggestion for later agent
// choices. A saved pair that is not connected stays listed, never replaced.
export function createPlace(machineSelect, projectSelect, changed) {
  let machines = [], key;
  const find = () => machines.find(m => m.name === machineSelect.value);
  function draw(machine, project) {
    const next = JSON.stringify([machines.map(m => [m.name, m.transport, m.projects]), machine, project]);
    if (next === key) return;
    key = next;
    const hosts = machines.map(m => [m.name, m.name + (m.transport === "ssh" ? " · SSH" : m.transport ? " · " + m.transport : "")]);
    if (machine && !machines.some(m => m.name === machine)) hosts.push([machine, machine + " (offline)"]);
    options(machineSelect, [["", "No default"], ...hosts], machine);
    const projects = (find()?.projects || []).map(p => [p, p]);
    if (project && !projects.some(([p]) => p === project)) projects.push([project, project + " (not available)"]);
    options(projectSelect, [["", machine ? projects.length ? "No default" : "No projects allowed there" : "Choose a machine first"], ...projects], project);
    projectSelect.disabled = !projects.length;
  }
  const value = () => ({ machine: machineSelect.value, project: machineSelect.value ? projectSelect.value : "" });
  machineSelect.onchange = () => {
    draw(machineSelect.value, "");
    changed();
  };
  projectSelect.onchange = () => {
    draw(machineSelect.value, projectSelect.value);
    changed();
  };
  return {
    value,
    set: ({ machine = "", project = "" } = {}) => draw(machine, project),
    machines(next) {
      machines = next;
      draw(machineSelect.value, projectSelect.value);
    },
    problem() {
      const { machine, project } = value();
      if (machine && !find()) return "Machine " + machine + " is offline. Choose another or No default.";
      if (project && !find().projects?.includes(project)) return "Project " + project + " is not available on " + machine + ". Choose another or No default.";
      return "";
    },
  };
}

// Running rooms and terminal members use a single step with the same picker.
export function createSetup(form, ctx) {
  const fields = form.elements;
  const catalog = createSessionCatalog(form, ctx);
  const picker = ctx.tabs(fields.session);
  const place = createPlace(fields.room_machine, fields.room_project, () => {
    prefer();
    ctx.changed();
  });
  let step = 1, autoTitle = true, autoName = true, notice = "", saved = false, arrived = 0;
  // Text of a guided room that was closed without saving, for this tab only.
  const kept = {};

  const start = () => fields.start.value;
  const guided = () => ["task", "research"].includes(start());
  const live = () => start() === "live";
  const member = () => {
    const t = picker.value();
    return t && terminalAgent(t, fields.terminal_name.value.trim());
  };
  function suggestTab(creating) {
    const t = picker.value();
    const names = t && liveNames(t, creating ? [] : ctx.names());
    if (creating && autoTitle) fields.title.value = names?.title || "";
    if (autoName) fields.terminal_name.value = names?.name || "";
  }
  function suggestAgentTitle() {
    if (!autoTitle || start() !== "agent") return;
    const project = fields.project.value, name = fields.name.value.trim();
    const suffix = name ? " · @" + name : "";
    fields.title.value = project ? project.slice(0, fields.title.maxLength - suffix.length) + suffix : "";
  }
  function tabProblem(creating) {
    if (!ctx.supportsTabs()) return "Update the Tether server to choose a live tab.";
    const invalid = picker.problem();
    if (invalid) return invalid;
    const name = fields.terminal_name.value.trim().toLowerCase();
    if (name === "you" || (!creating && ctx.names().some(n => n.toLowerCase() === name))) return "Choose a unique agent name.";
    return "";
  }
  const joins = () => start() === "agent" || (guided() && fields.join.value === "yes");

  // An agent form nobody changed yet starts at the room's default place.
  function prefer() {
    const { machine, project } = place.value();
    if (joins()) ctx.chooser.prefer(machine, project);
  }
  function suggest() {
    if (!autoTitle || !guided()) return;
    const line = fields.brief.value.split("\n").map(t => t.replace(/\s+/g, " ").trim()).find(Boolean) || "";
    fields.title.value = line.length > 80 ? line.slice(0, 80).replace(/\s+\S*$/, "") + "…" : line;
  }
  fields.title.addEventListener("input", () => { autoTitle = !fields.title.value; });
  fields.brief.addEventListener("input", suggest);
  fields.source_url.addEventListener("input", () => ctx.changed());
  fields.session.addEventListener("change", () => suggestTab(live()));
  fields.terminal_name.addEventListener("input", () => {
    autoName = !fields.terminal_name.value;
    ctx.changed();
  });
  for (const input of fields.start) input.addEventListener("change", () => {
    if (catalog.on()) catalog.open();
    else if (live()) suggestTab(true);
    else if (start() === "agent") {
      ctx.chooser.defaultName();
      suggestAgentTitle();
    }
    else if (guided()) suggest();
    else if (autoTitle) fields.title.value = "";
  });
  for (const input of fields.join) input.addEventListener("change", prefer);
  // The second click of a double click must not land on the next step's button.
  el("room-submit").addEventListener("click", e => {
    if (e.detail > 1 && Date.now() - arrived < 600) e.preventDefault();
  });
  form.addEventListener("keydown", e => {
    if (e.key === "Enter" && e.repeat && e.target.tagName !== "TEXTAREA") e.preventDefault();
  });
  el("setup-back").onclick = () => go(step - 1);
  el("setup-restart").onclick = () => {
    delete kept.text;
    const value = start();
    form.reset();
    clear();
    for (const input of fields.start) input.checked = input.value === value;
    ctx.chooser.open("create");
    ctx.changed();
    focus();
  };

  function focus() {
    el("room-modal").scrollTop = 0;
    (step === 3 ? el("setup-step") : step === 2 ? fields.room_machine
      : guided() ? fields.brief : fields.title).focus();
  }
  function go(next) {
    step = next;
    arrived = Date.now();
    ctx.changed();
    focus();
  }
  function clear() {
    step = 1;
    autoTitle = autoName = true;
    saved = false;
    notice = "";
    picker.open();
    place.set();
  }

  function body() {
    if (catalog.on()) return catalog.body();
    const data = { title: fields.title.value.trim() };
    if (live()) return { ...data, purpose: "live", agent: member() };
    if (guided()) {
      const { machine, project } = place.value(), source = fields.source_url.value.trim(), text = fields.brief.value.trim();
      data.purpose = start();
      if (text) data.brief = text;
      if (source) data.source_url = source;
      if (machine) data.machine = machine;
      if (project) data.project = project;
    }
    if (joins()) {
      const terminal = ctx.chooser.terminal();
      data.agent = { ...ctx.chooser.agent(), ...terminal };
    }
    return data;
  }
  const access = a => a.permission === "workspace-write" ? "Workspace write" : "Read only";
  function review() {
    const b = body(), a = b.agent;
    const rows = [["Type", PURPOSES[b.purpose]], ["Title", b.title], [briefName(b.purpose), b.brief], ["Source link", b.source_url],
      ["Default place", b.machine ? b.machine + (b.project ? " / " + b.project : ", no project") : "None"],
      ["Agent", a ? "@" + a.name + " · " + providerName(a.provider) + " on " + a.machine + " / " + a.project : "None yet"]];
    if (a) rows.push(["Permission", access(a)], ["Role", a.role], ["Claude profile", a.claude_profile], ["Model", a.model || "Default"],
      ["Icon", a.icon], ["Color", a.color && colorLabel(a)], ["Pinned terminal", a.tab && a.tab.name + " · " + a.terminal]);
    el("setup-review").replaceChildren(...rows.filter(([, v]) => v).flatMap(([k, v]) => [node("dt", k), node("dd", v)]));
  }

  return {
    joins, body, guided, member, tabProblem, suggestAgentTitle, catalog,
    add(session) {
      catalog.open(null, true);
      autoName = true;
      picker.open({ session });
      suggestTab(false);
    },
    focusTab: picker.focus,
    // The agent form shows on its own step, or at once for the short path.
    choosing: () => joins() && (!guided() || step === 2),
    agentDue: () => joins() && (!guided() || step > 1),
    last: () => !guided() || step === 3,
    machines(next) { place.machines(next); catalog.reported(); },
    refresh() { picker.refresh(); },
    // Call after form.reset() and chooser.open().
    open(session) {
      clear();
      catalog.open(session);
      if (session) return;
      const draft = kept.text;
      if (draft && ctx.supported()) {
        for (const name of ["start", "title", "brief", "source_url", "join"]) fields[name].value = draft[name];
        autoTitle = draft.autoTitle;
        place.set(draft.place);
        prefer();
        notice = "Your unsaved draft is back.";
      }
    },
    keep() {
      if (saved || !guided()) return;
      const draft = { autoTitle, place: place.value() };
      for (const name of ["start", "title", "brief", "source_url", "join"]) draft[name] = fields[name].value;
      if (draft.brief.trim() || draft.source_url.trim() || (draft.title && !autoTitle)) kept.text = draft;
    },
    // Only a confirmed save forgets the draft.
    saved(payload) {
      saved = true;
      if (payload.purpose !== "live" && !payload.attach) delete kept.text;
    },
    layout(creating, adding) {
      const more = ctx.supported(), many = guided(), show = (id, on) => { el(id).hidden = el(id).disabled = !on; };
      const first = creating && (!many || step === 1);
      catalog.layout(creating, adding);
      show("start-field", first && !catalog.savedRoom());
      for (const input of fields.agent_kind) {
        const supported = input.value === "attach" ? catalog.supported() : input.value === "live" ? ctx.supportsTabs() : true;
        input.closest("label").hidden = !supported && !input.checked;
      }
      for (const input of fields.start) {
        const supported = input.value === "attach" ? catalog.supported() : input.value === "live" ? ctx.supportsTabs() : more;
        if (!["empty", "agent"].includes(input.value)) input.closest("label").hidden = !supported && !input.checked;
      }
      el("setup-old").hidden = !first || more;
      el("setup-step").hidden = !creating || !many;
      el("setup-step").textContent = "Step " + step + " of 3 · " + ["", "What it is about", "Where and who", "Check before saving"][step];
      el("setup-kept").hidden = !first || !notice;
      show("brief-field", first && many);
      show("session-field", (first && live()) || (adding && fields.agent_kind.value === "live"));
      show("source-field", first && many);
      show("place-field", creating && many && step === 2);
      if (many) {
        el("brief-label").textContent = start() === "research" ? "What do you want to find out?" : "What needs to be done?";
        fields.brief.placeholder = start() === "research" ? "Which queue library fits our worker, and why?" : "Fix the totals on the checkout page. Tests must pass.";
      }
      const reviewing = creating && many && step === 3;
      el("setup-review").hidden = !reviewing;
      if (reviewing) review();
      el("setup-back").hidden = !creating || !many || step === 1;
      el("setup-summary").hidden = !creating || live() || catalog.on() || (many && step < 3);
      const a = joins() && !many ? ctx.chooser.agent() : null;
      el("setup-summary").textContent = many ? "Create saves exactly this. No message is sent, no agent starts and nothing is typed."
        : a ? "Saves the room and " + (a.name ? "@" + a.name : "one agent") + ". Nothing starts until you send a message."
        : "Saves an empty room with this title. Nothing starts.";
      return first && !catalog.selecting();
    },
    // What stops the current step, or an empty string.
    problem() {
      if (catalog.on()) return catalog.problem();
      if (live()) return tabProblem(true);
      if (!guided()) return "";
      if (!ctx.supported()) return "This Tether server cannot save this kind of room yet. Update it, or choose Empty room.";
      const link = fields.source_url.value.trim();
      if (link && linkProblem(link)) return "Source link: " + linkProblem(link);
      if (step > 1 && place.problem()) return place.problem();
      const f = fields;
      if (step === 3 && joins() && !(f.machine.value && f.project.value && f.provider.value)) return "The agent's machine changed. Go back and choose it again.";
      return "";
    },
    // Move on, or return what is missing.
    next() {
      if (step === 1 && !fields.brief.value.trim()) return "Write the " + (start() === "task" ? "task" : "question") + " first.";
      go(step + 1);
      return "";
    },
  };
}
