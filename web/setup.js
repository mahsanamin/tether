// New room: what it is for, where it works, who joins, and a review of what
// will be saved. It only builds one request. Nothing here starts an agent,
// attaches a session or sends a message.
import { providerName, searchable } from "./agents.js?v=50";
import { el, linkProblem, node, options } from "./dom.js?v=50";
import { colorLabel } from "./identity.js?v=50";

export const PURPOSES = { general: "Room", task: "Task", research: "Research", live: "Running session" };
export const briefName = purpose => ({ task: "Task", research: "Question" }[purpose] || "Brief");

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

// ctx: supported(), sessions() as {machine, session, transport} pairs, chooser,
// changed() after a choice, and back focus is handled here.
export function createSetup(form, ctx) {
  const fields = form.elements;
  const picker = searchable(fields.session, "sessions");
  const place = createPlace(fields.room_machine, fields.room_project, () => {
    prefer();
    ctx.changed();
  });
  let step = 1, autoTitle = true, placed = false, pairs = [], notice = "", saved = false, arrived = 0;
  // Text of a guided room that was closed without saving, for this tab only.
  const kept = {};

  const start = () => fields.start.value;
  const guided = () => ["task", "research", "live"].includes(start());
  const slot = () => start() === "live" ? "live" : "text";
  const pair = () => {
    try { return JSON.parse(fields.session.value); } catch { return null; }
  };
  const nameOf = ([machine, session]) => session + " on " + machine;
  const listed = p => !!p && pairs.some(o => o.machine === p[0] && o.session === p[1]);
  const joins = () => start() === "agent" || (guided() && fields.join.value === "yes");

  // An agent form nobody changed yet starts at the room's default place.
  function prefer() {
    const { machine, project } = place.value();
    if (joins()) ctx.chooser.prefer(machine, project);
  }
  function sessions(chosen = fields.session.value) {
    pairs = ctx.sessions();
    const items = pairs.map(p => ({ value: JSON.stringify([p.machine, p.session]),
      label: p.session + " on " + p.machine + (p.transport === "ssh" ? " · SSH" : "") }));
    let gone = "";
    try { gone = chosen && !items.some(i => i.value === chosen) ? nameOf(JSON.parse(chosen)) : ""; } catch {}
    if (gone) items.push({ value: chosen, label: gone + " (not available)" });
    picker.set([{ value: "", label: pairs.length ? "Choose a session" : "No running sessions" }, ...items], chosen || "");
  }
  // A title follows the brief or the session until it is edited.
  function suggest() {
    if (!autoTitle || !guided()) return;
    const chosen = pair();
    const line = fields.brief.value.split("\n").map(t => t.replace(/\s+/g, " ").trim()).find(Boolean) || "";
    fields.title.value = start() === "live" ? chosen ? nameOf(chosen).slice(0, 160) : ""
      : line.length > 80 ? line.slice(0, 80).replace(/\s+\S*$/, "") + "…" : line;
  }
  fields.title.addEventListener("input", () => { autoTitle = !fields.title.value; });
  fields.brief.addEventListener("input", suggest);
  fields.source_url.addEventListener("input", () => ctx.changed());
  fields.session.addEventListener("change", () => {
    const chosen = pair();
    if (chosen && !placed) place.set({ machine: chosen[0] });
    suggest();
  });
  for (const select of [fields.room_machine, fields.room_project]) select.addEventListener("change", () => { placed = true; });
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
    delete kept[slot()];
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
      : start() === "live" ? fields.session : guided() ? fields.brief : fields.title).focus();
  }
  function go(next) {
    step = next;
    arrived = Date.now();
    ctx.changed();
    focus();
  }
  function clear() {
    step = 1;
    autoTitle = true;
    placed = saved = false;
    notice = "";
    picker.clear();
    place.set();
    sessions("");
  }

  function body() {
    const data = { title: fields.title.value.trim() };
    if (guided()) {
      const { machine, project } = place.value(), source = fields.source_url.value.trim(), text = fields.brief.value.trim();
      data.purpose = start();
      if (start() !== "live" && text) data.brief = text;
      if (source) data.source_url = source;
      if (machine) data.machine = machine;
      if (project) data.project = project;
      if (start() === "live") data.shared_terminal = { machine: pair()[0], session: pair()[1] };
    }
    if (joins()) {
      const terminal = ctx.chooser.terminal();
      data.agent = terminal ? { ...ctx.chooser.agent(), terminal } : ctx.chooser.agent();
    }
    return data;
  }
  const access = a => a.permission === "workspace-write" ? "Workspace write" : "Read only";
  function review() {
    const b = body(), a = b.agent;
    const rows = [["Type", PURPOSES[b.purpose]], ["Title", b.title], [briefName(b.purpose), b.brief], ["Source link", b.source_url],
      ["Session", b.shared_terminal && b.shared_terminal.session + " on " + b.shared_terminal.machine],
      ["Default place", b.machine ? b.machine + (b.project ? " / " + b.project : ", no project") : "None"],
      ["Agent", a ? "@" + a.name + " · " + providerName(a.provider) + " on " + a.machine + " / " + a.project : "None yet"]];
    if (a) rows.push(["Permission", access(a)], ["Role", a.role], ["Claude profile", a.claude_profile], ["Model", a.model || "Default"],
      ["Icon", a.icon], ["Color", a.color && colorLabel(a)], ["Pinned terminal", a.terminal]);
    el("setup-review").replaceChildren(...rows.filter(([, v]) => v).flatMap(([k, v]) => [node("dt", k), node("dd", v)]));
  }

  return {
    joins, body, guided,
    // The agent form shows on its own step, or at once for the short path.
    choosing: () => joins() && (!guided() || step === 2),
    agentDue: () => joins() && (!guided() || step > 1),
    last: () => !guided() || step === 3,
    machines(next) { place.machines(next); },
    refresh() { sessions(); },
    // Call after form.reset() and chooser.open(). session is an exact pair.
    open(session) {
      clear();
      const draft = session ? null : kept.text || kept.live;
      if (session) {
        for (const input of fields.start) input.checked = input.value === "live";
        sessions(JSON.stringify([session.machine, session.session]));
        place.set({ machine: session.machine });
        suggest();
      } else if (draft && ctx.supported()) {
        for (const name of ["start", "title", "brief", "source_url", "join"]) fields[name].value = draft[name];
        autoTitle = draft.autoTitle;
        placed = draft.placed;
        place.set(draft.place);
        sessions(draft.session);
        prefer();
        notice = "Your unsaved draft is back.";
      }
    },
    keep() {
      if (saved || !guided()) return;
      const draft = { autoTitle, placed, place: place.value(), session: fields.session.value };
      for (const name of ["start", "title", "brief", "source_url", "join"]) draft[name] = fields[name].value;
      if (draft.brief.trim() || draft.source_url.trim() || draft.session || (draft.title && !autoTitle)) kept[slot()] = draft;
    },
    // Only a confirmed save forgets the draft.
    saved(payload) {
      saved = true;
      delete kept[payload.purpose === "live" ? "live" : "text"];
    },
    layout(creating) {
      const more = ctx.supported(), many = guided(), show = (id, on) => { el(id).hidden = el(id).disabled = !on; };
      const first = creating && (!many || step === 1);
      show("start-field", first);
      for (const input of fields.start) {
        if (!["empty", "agent"].includes(input.value)) input.closest("label").hidden = !more && !input.checked;
      }
      el("setup-old").hidden = !first || more;
      el("setup-step").hidden = !creating || !many;
      el("setup-step").textContent = "Step " + step + " of 3 · " + ["", "What it is about", "Where and who", "Check before saving"][step];
      el("setup-kept").hidden = !first || !notice;
      show("brief-field", first && many && start() !== "live");
      show("session-field", first && start() === "live");
      show("source-field", first && many);
      show("place-field", creating && many && step === 2);
      if (many) {
        el("brief-label").textContent = start() === "research" ? "What do you want to find out?" : "What needs to be done?";
        fields.brief.placeholder = start() === "research" ? "Which queue library fits our worker, and why?" : "Fix the totals on the checkout page. Tests must pass.";
      }
      el("session-note").textContent = pairs.length ? "The room keeps a link to this exact session. It is not opened or typed into."
        : "Start a Zellij session on a connected computer first, or choose another kind of room.";
      const reviewing = creating && many && step === 3;
      el("setup-review").hidden = !reviewing;
      if (reviewing) review();
      el("setup-back").hidden = !creating || !many || step === 1;
      el("setup-summary").hidden = !creating || (many && step < 3);
      const a = joins() && !many ? ctx.chooser.agent() : null;
      el("setup-summary").textContent = many ? "Create saves exactly this. No message is sent, no agent starts and nothing is typed."
        : a ? "Saves the room and " + (a.name ? "@" + a.name : "one agent") + ". Nothing starts until you send a message."
        : "Saves an empty room with this title. Nothing starts.";
      return first;
    },
    // What stops the current step, or an empty string.
    problem() {
      if (!guided()) return "";
      if (!ctx.supported()) return "This Tether server cannot save this kind of room yet. Update it, or choose Empty room.";
      const chosen = pair();
      if (start() === "live" && chosen && !listed(chosen)) return nameOf(chosen) + " is not available. Choose another session.";
      const link = fields.source_url.value.trim();
      if (link && linkProblem(link)) return "Source link: " + linkProblem(link);
      if (step > 1 && place.problem()) return place.problem();
      const f = fields;
      if (step === 3 && joins() && !(f.machine.value && f.project.value && f.provider.value)) return "The agent's machine changed. Go back and choose it again.";
      return "";
    },
    // Move on, or return what is missing.
    next() {
      if (step === 1 && start() !== "live" && !fields.brief.value.trim()) return "Write the " + (start() === "task" ? "task" : "question") + " first.";
      if (step === 1 && start() === "live" && !pair()) return "Choose a session.";
      go(step + 1);
      return "";
    },
  };
}
