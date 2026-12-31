// Work keeps the owner's saved details separate from message excerpts and
// reports (reports.js) and session statements (statements.js). Neither source
// ever fills in the editor or the copies.
import { anchor, button, copyField, el, linkProblem, node, options, same } from "./dom.js?v=101";
import { copyText, roomLink } from "./links.js?v=101";
import { createReports } from "./reports.js?v=101";
import { statusOf } from "./roomlist.js?v=101";
import { createSeen } from "./seen.js?v=101";
import { createStatements, mark } from "./statements.js?v=101";
import { briefName, createPlace, PURPOSES } from "./setup.js?v=101";
import { clip } from "./turns.js?v=101";

const TEXT = ["title", "brief", "source_url", "intent", "context", "now", "next"];
const LABELS = { title: "Title", brief: "Brief", source_url: "Source link", intent: "Intent", context: "Current summary", now: "Now",
  next: "Next", links: "Links", outcomes: "Outcomes", place: "Default machine and project" };
const details = r => ({
  ...Object.fromEntries(TEXT.map(k => [k, r[k] || ""])), links: r.links || [], outcomes: r.outcomes || [],
  place: { machine: r.machine || "", project: r.project || "" },
});
// What the marks compare: all of it except the title, which the header shows.
const planOf = r => {
  if (r.revision === undefined) return null;
  const { title, ...plan } = details(r);
  return plan;
};
const equal = (a, b) => !!a && !!b && a.machine === b.machine && a.session === b.session;
const briefText = r => r.brief ? [r.brief, r.source_url && !linkProblem(r.source_url) && "Source: " + r.source_url].filter(Boolean).join("\n\n") : "";
const plain = v => typeof v === "string" ? v : Array.isArray(v) ? v.join("\n") : v.machine ? v.machine + (v.project ? " / " + v.project : "") : "";

// Keep even a multi-page brief scannable. Expand in place, with a single
// copy of the text. Only a complete, checked address can become a link.
function fact(label, value, link) {
  const short = clip(value, 140).split(/\r\n?|\n/, 4);
  const start = short.length > 3 ? short.slice(0, 3).join("\n") + "…" : short.join("\n");
  const full = () => link ? anchor(value) : document.createTextNode(value);
  const line = node("p");
  if (start === value) line.append(full());
  else {
    const more = button("Show more", () => {
      const open = more.getAttribute("aria-expanded") !== "true";
      line.firstChild.replaceWith(open ? full() : document.createTextNode(start));
      more.textContent = open ? "Show less" : "Show more";
      more.setAttribute("aria-expanded", String(open));
    }, "work-more");
    more.setAttribute("aria-expanded", "false");
    more.setAttribute("aria-label", "Show more or less of " + label);
    line.append(start, more);
  }
  return line;
}

// What can be done with a room in its present state, for this server.
const ACTIONS = {
  open: [["room_rename", "Rename"], ["room_close", "Close room"], ["room_archive", "Archive"]],
  closed: [["room_reopen", "Reopen"], ["room_archive", "Archive"]],
  archived: [["room_restore", "Restore"]],
};
const DELETE = ["room_delete", "Delete room"];
export const roomActions = (r, supports) => [...ACTIONS[statusOf(r)].filter(([type]) => type === "room_rename" || supports(type)), DELETE];

// ctx: room(), rooms(), supports(name), online(), locked(), request(type, data, extra),
// edit(type) for a named confirmation, live(pair), chooseTab(pair),
// addressed(agentId, text), closed() after the panel hides, open(target) to
// show a message.
export function createWork(ctx) {
  const panel = el("room-work"), form = el("work-form"), fields = form.elements;
  const reports = createReports(ctx), seen = createSeen(planOf);
  const statements = createStatements({ online: ctx.online, open: r => statusOf(r) === "open" });
  // Unsaved edits per room: the saved values they started from, the edited
  // values and the revision they were checked against. Kept in this tab only.
  const drafts = new Map(), conflicts = new Map();
  let saving = null, shownRoom, formKey, looked = null, liveKey, error = "";
  const place = createPlace(fields.place_machine, fields.place_project, () => input("place", place.value()));
  const draft = () => drafts.get(ctx.room()?.id);
  const dirty = d => Object.keys(d.base).filter(k => !same(clean(k, d.values[k]), d.base[k]));
  // Blank rows are not saved. Text is trimmed the way it will be sent.
  function clean(key, value) {
    if (Array.isArray(value)) return value.map(v => v.trim()).filter(Boolean);
    return typeof value === "string" ? value.trim() : value;
  }

  function input(key, value) {
    const d = draft();
    if (!d) return;
    d.values[key] = value;
    error = "";
    tools();
  }
  for (const key of TEXT) fields[key].oninput = () => input(key, fields[key].value);

  // Native focus scrolling can put a field behind either sticky bar. Adjust
  // only the panel, including when a keyboard or a save message takes space.
  const editor = el("work-fields"), foot = form.querySelector(".work-foot");
  function revealField() {
    const field = document.activeElement;
    if (!editor.contains(field) || !field.getClientRects().length) return;
    const box = field.getBoundingClientRect(), top = el("work-head").getBoundingClientRect().bottom + 6;
    const bottom = Math.min(panel.getBoundingClientRect().bottom, foot.getBoundingClientRect().top) - 6;
    if (box.top < top) panel.scrollTop += box.top - top;
    else if (box.bottom > bottom) panel.scrollTop += Math.min(box.top - top, box.bottom - bottom);
  }
  editor.addEventListener("focusin", revealField);
  const resize = new ResizeObserver(revealField);
  resize.observe(panel);
  resize.observe(foot);

  // One row per link or outcome.
  function rows(key) {
    const box = el("work-" + key), list = draft().values[key];
    const what = key === "links" ? "link" : "outcome", max = 16;
    box.replaceChildren(...list.map((value, i) => {
      const row = node("div", null, "with-button"), field = node(key === "links" ? "input" : "textarea");
      if (key === "links") {
        field.type = "url";
        field.placeholder = "https://";
      } else field.rows = 2;
      field.maxLength = key === "links" ? 2048 : 1024;
      field.value = value;
      field.setAttribute("aria-label", LABELS[key].slice(0, -1) + " " + (i + 1));
      field.oninput = () => {
        list[i] = field.value;
        input(key, list);
      };
      const drop = button("Remove", () => {
        list.splice(i, 1);
        input(key, list);
        rows(key);
        (box.querySelectorAll("input,textarea")[Math.min(i, list.length - 1)] || box.querySelector(".add-row")).focus();
      });
      drop.setAttribute("aria-label", "Remove " + what + " " + (i + 1));
      row.append(field, drop);
      return row;
    }));
    const add = button("+ Add " + what, () => {
      list.push("");
      input(key, list);
      rows(key);
      [...box.querySelectorAll("input,textarea")].at(-1).focus();
    }, "add-row");
    add.disabled = list.length >= max;
    box.append(add);
  }
  function fill() {
    const { values } = draft();
    for (const key of TEXT) if (fields[key].value !== values[key]) fields[key].value = values[key];
    place.set(values.place);
    for (const key of ["links", "outcomes"]) rows(key);
  }

  // Follow newer saved values without touching what was edited here. A field
  // edited in both places waits for a decision.
  function follow(r) {
    const d = drafts.get(r.id);
    if (!d || d.revision === r.revision) return;
    const latest = details(r), open = conflicts.get(r.id) || new Map();
    for (const key of Object.keys(d.base)) {
      const edited = !same(clean(key, d.values[key]), d.base[key]);
      if (same(latest[key], d.base[key])) {
        open.delete(key);
        continue;
      }
      if (!edited || same(clean(key, d.values[key]), latest[key])) {
        d.base[key] = latest[key];
        d.values[key] = structuredClone(latest[key]);
        open.delete(key);
      } else open.set(key, latest[key]);
    }
    d.revision = r.revision;
    conflicts.set(r.id, open);
    if (r === ctx.room()) fill();
  }
  function settle(key, mine) {
    const d = draft(), open = conflicts.get(ctx.room().id), latest = open.get(key);
    d.base[key] = structuredClone(latest);
    if (!mine) d.values[key] = structuredClone(latest);
    open.delete(key);
    seen.settle(ctx.room(), key);
    fill();
    render();
    (open.size ? el("work-conflict").querySelector("button") : el("work-save")).focus();
  }

  function problem(d) {
    if (!ctx.supports("room_update")) return "This server cannot save room details. Your edits stay here.";
    if (!d.values.title.trim()) return "Enter a title.";
    const source = d.values.source_url.trim();
    if (source && linkProblem(source)) return "Source link: " + linkProblem(source);
    for (const link of clean("links", d.values.links)) if (linkProblem(link)) return link.slice(0, 60) + ": " + linkProblem(link);
    return dirty(d).includes("place") ? place.problem() : "";
  }
  // Save state and conflicts, redrawn on their own so typing keeps its caret.
  function tools() {
    const d = draft();
    if (!d) return;
    const open = conflicts.get(ctx.room().id), count = dirty(d).length, box = el("work-conflict");
    const key = JSON.stringify([...(open || [])]);
    if (box.dataset.key !== key) {
      box.dataset.key = key;
      box.replaceChildren(node("strong", "Changed in another browser while you were editing"), ...[...(open || [])].map(([name, latest]) => {
        const row = node("div"), act = node("div", null, "actions");
        act.append(button("Keep mine", () => settle(name, true)), button("Use the saved one", () => settle(name, false)));
        row.append(node("span", LABELS[name] + " is now saved as:"), node("p", plain(latest) || "(empty)", "saved-value"), act);
        return row;
      }));
    }
    box.hidden = !open?.size;
    const wrong = problem(d);
    el("work-save").disabled = ctx.locked() || !!open?.size || !!wrong || !count;
    el("work-fields").disabled = !!saving;
    el("work-status").textContent = saving ? "Saving…" : error || wrong || (open?.size ? "Choose what to keep above, then save."
      : !ctx.online() ? "Offline. Your edits stay in this tab." : count ? "Not saved yet." : "");
  }
  form.onsubmit = event => {
    event.preventDefault();
    const r = ctx.room(), d = draft();
    if (!d || el("work-save").disabled) return;
    const patch = {}, own = {};
    for (const key of dirty(d)) {
      const value = clean(key, d.values[key]);
      own[key] = structuredClone(value);
      if (key !== "place") patch[key] = value;
      else if (value.machine !== d.base.place.machine) Object.assign(patch, value);
      else patch.project = value.project;
    }
    error = "";
    const id = r.id;
    seen.sent(id, d.revision, own);
    const sent = ctx.request("room_update", { room_id: id, expected_revision: d.revision, ...patch }, {
      done() {
        drafts.delete(id);
        conflicts.delete(id);
      },
      fail(message) {
        error = message;
        seen.refused(id);
      },
      settled() { saving = null; },
    });
    if (sent) saving = id;
    else seen.refused(id);
    tools();
  };
  function edit() {
    const r = ctx.room();
    if (!drafts.has(r.id)) drafts.set(r.id, { revision: r.revision, base: details(r), values: structuredClone(details(r)) });
    error = "";
    render();
    fields.intent.focus();
  }
  el("work-edit").onclick = edit;
  el("work-cancel").onclick = () => {
    const id = ctx.room().id;
    drafts.delete(id);
    conflicts.delete(id);
    render();
    el("work-edit").focus();
  };

  // Each saved value keeps its place on the page until it changes itself, so
  // news about another one leaves a selection alone.
  const facts = new Map();
  let factsRoom;
  function view(r, changed) {
    const d = details(r), box = el("work-facts"), wanted = [];
    if (factsRoom !== r.id) {
      facts.clear();
      box.replaceChildren();
    }
    factsRoom = r.id;
    const put = (name, label, value) => {
      if (!value.length) return;
      const key = JSON.stringify([label, value]);
      let row = facts.get(name);
      if (row?.key !== key) {
        row?.dt.remove();
        row?.dd.remove();
        row = { key, dt: node("dt", label + " "), dd: node("dd") };
        row.dt.dataset.field = name;
        const list = Array.isArray(value);
        row.dd.append(fact(label, list ? value[0] : value, name === "links" || name === "source_url"));
        if (list && value.length > 1) {
          const all = button("All " + value.length + " saved " + label.toLowerCase(),
            () => reports.choose(name === "links" ? "links" : "results", all), "work-more");
          row.dd.append(all);
        }
        facts.set(name, row);
      }
      mark(row.dt, changed.includes(name));
      wanted.push(name);
    };
    put("brief", briefName(r.purpose), d.brief);
    put("source_url", "Source", d.source_url);
    for (const name of ["intent", "context", "now", "next", "links", "outcomes"]) put(name, LABELS[name], d[name]);
    put("place", "Default place", plain(d.place));
    for (const [name, { dt, dd }] of facts) if (!wanted.includes(name)) {
      dt.remove();
      dd.remove();
      facts.delete(name);
    }
    let at = box.firstChild;
    for (const { dt, dd } of wanted.map(name => facts.get(name))) {
      if (dt === at) at = dd.nextSibling;
      else box.insertBefore(dt, at), box.insertBefore(dd, at);
    }
  }

  // ---------- changed since the last look ----------
  // A field that waits for a decision is already named in the edit form.
  function news(r) {
    const { fields: names, members } = seen.changes(r), open = conflicts.get(r.id);
    return { fields: names.filter(name => !open?.has(name)), members };
  }
  function tell(r, { fields: names, members }) {
    const list = [...names.map(name => name === "brief" ? briefName(r.purpose) : LABELS[name]),
      ...(r.members || []).filter(m => members.has(m.id)).map(m => "statement of " + m.name)];
    const text = list.length ? "Changed elsewhere since you last looked: " + list.slice(0, 5).join(", ") + (list.length > 5 ? " and " + (list.length - 5) + " more" : "") + "." : "";
    if (el("work-changed-text").textContent !== text) el("work-changed-text").textContent = text;
    el("work-changed").hidden = !text;
  }
  // The button says so while Work is closed.
  function badge(r) {
    const b = el("show-work"), found = r && panel.hidden && seen.changes(r), on = !!found && found.fields.length + found.members.size > 0;
    b.toggleAttribute("data-changed", on);
    if (on) b.setAttribute("aria-label", "Work, changed since you last looked");
    else b.removeAttribute("aria-label");
    b.title = on ? "The plan or a session's statement changed" : "";
  }
  // It counts as seen only if it was on screen, not behind the results.
  function look(r) {
    if (!r || document.hidden || reports.panel() !== "details" || !panel.getClientRects().length) return;
    seen.look(r);
    looked = r.id;
  }
  function left() {
    if (looked) seen.leave(looked);
    looked = null;
  }
  el("work-seen").onclick = () => {
    look(ctx.room());
    left();
    render();
    el("work-title").focus({ preventScroll: true });
  };
  // Hold what is being read in place while something above it changes.
  function steady(draw) {
    const top = item => item.getBoundingClientRect().top, edge = el("work-head").getBoundingClientRect().bottom, active = document.activeElement;
    const inView = item => item.getClientRects().length && top(item) >= edge && top(item) < top(panel) + panel.clientHeight;
    const near = panel.scrollTop > 0 && (panel.contains(active) && inView(active) ? active
      : [...panel.querySelectorAll(":scope>*,#work-facts>*,.statement")].find(inView));
    const before = near && top(near);
    draw();
    if (near && near.isConnected && near.getClientRects().length) panel.scrollTop += top(near) - before;
  }

  // Copy what is saved, only when asked, to use anywhere else.
  const COPY = {
    "copy-brief": briefText,
    "copy-work": r => {
      const parts = ["intent", "now", "next", "context"].filter(k => r[k]).map(k => (k === "context" ? "Context" : LABELS[k]) + ":\n" + r[k]);
      for (const k of ["links", "outcomes"]) {
        const items = (r[k] || []).filter(v => k === "outcomes" || !linkProblem(v));
        if (items.length) parts.push(LABELS[k] + ":\n" + items.map(v => "- " + v).join("\n"));
      }
      return parts.length ? [r.title, ...parts].join("\n\n") : "";
    },
  };
  let copyRoom = null, copyTimer;
  function copied(text, manual = "") {
    clearTimeout(copyTimer);
    el("copy-status").textContent = text;
    el("copy-text").value = manual;
    el("copy-manual").hidden = !manual;
  }
  function copies(r) {
    if (copyRoom !== r.id) copied("");
    copyRoom = r.id;
    el("copy-brief").textContent = "Copy " + briefName(r.purpose).toLowerCase();
    for (const [id, make] of Object.entries(COPY)) el(id).hidden = !make(r);
  }
  for (const [id, make] of Object.entries(COPY)) el(id).onclick = async () => {
    const r = ctx.room(), text = make(r), done = await copyText(text);
    if (ctx.room()?.id !== r.id) return;
    copied(done ? "Copied." : "This browser did not allow copying. Copy it here:", done ? "" : text);
    if (done) copyTimer = setTimeout(() => copied(""), 2500);
    else {
      el("copy-text").focus();
      el("copy-text").select();
    }
    el("copy-close").onclick = () => {
      copied("");
      el(id).focus();
    };
  };

  // Keep historical session links in Work. Opening one requires a named
  // agent and an explicit tab choice. Never attach this session by name.
  const unshare = el("share-dialog");
  let removing;
  function confirmLink() {
    if (!unshare.open) return;
    const r = ctx.room();
    if (r?.id !== removing.room_id || statusOf(r) !== "open"
      || !r.terminals?.some(t => equal(t, removing))) return unshare.close();
    el("share-confirm").disabled = ctx.locked();
  }
  el("share-cancel").onclick = () => unshare.close();
  el("share-confirm").onclick = () => {
    confirmLink();
    if (!unshare.open || ctx.locked()) return;
    unshare.close();
    ctx.request("room_terminal_unlink", removing);
  };
  function live(r) {
    const box = el("work-live"), source = r.live_source, links = r.terminals || [], open = statusOf(r) === "open";
    box.hidden = !source && !links.length;
    if (box.hidden) return;
    const name = t => t.session + " on " + t.machine;
    const key = JSON.stringify([r.id, source, links, open, ctx.locked(), links.map(ctx.live),
      ctx.supports("room_tabs"), ctx.supports("room_terminal_unlink"), r.agents.map(a => [a.machine, a.terminal])]);
    if (key === liveKey) return;
    liveKey = key;
    const parts = [node("h4", "Session history")];
    if (source && !links.some(p => equal(p, source))) parts.push(node("p", "Started from " + name(source)));
    for (const p of links) {
      const state = ctx.live(p);
      const label = { live: "Running", ended: "Ended", offline: "Machine offline" }[state];
      const prefix = equal(p, source) ? "Started from " : "";
      parts.push(node("p", prefix + name(p) + " · " + label, "session-line"));
      if (!open) continue;
      const row = node("div", null, "actions");
      if (ctx.supports("room_tabs") && !r.agents.some(a => a.machine === p.machine && a.terminal === p.session)) {
        const add = button("Add terminal shortcut", () => ctx.chooseTab(p), "open-shared");
        add.disabled = ctx.locked() || state !== "live";
        row.append(add);
      }
      if (ctx.supports("room_terminal_unlink")) {
        const stop = button("Remove session link", () => {
          removing = { room_id: r.id, machine: p.machine, session: p.session };
          el("share-title").textContent = "Remove session link?";
          el("share-text").textContent = "Remove " + name(p) + " from this room? The session keeps running and agent pins stay.";
          el("share-confirm").textContent = "Remove link";
          unshare.showModal();
          confirmLink();
          el("share-cancel").focus();
        }, "unlink-shared");
        stop.disabled = ctx.locked();
        row.append(stop);
      }
      if (row.childElementCount) parts.push(row);
    }
    box.replaceChildren(...parts);
  }

  // Move the brief into the message box for one chosen agent. Never sends.
  let agentsKey;
  function brief(r) {
    const agents = r.agents.filter(a => a.kind !== "terminal");
    const usable = statusOf(r) === "open" && !!r.brief && agents.length > 0;
    el("work-brief").hidden = !usable;
    if (!usable) return;
    const key = JSON.stringify([r.id, agents.map(a => [a.id, a.name])]);
    if (key === agentsKey) return;
    const select = el("brief-agent"), before = agentsKey?.includes(r.id) ? select.value : "";
    agentsKey = key;
    options(select, [...(agents.length > 1 ? [["", "Choose an agent"]] : []), ...agents.map(a => [a.id, "@" + a.name])], before);
    el("brief-draft").disabled = !select.value;
  }
  el("brief-agent").onchange = () => { el("brief-draft").disabled = !el("brief-agent").value; };
  el("brief-draft").onclick = () => {
    const r = ctx.room(), id = el("brief-agent").value;
    if (!r.agents.some(a => a.id === id && a.kind !== "terminal")) return;
    const text = briefText(r);
    close(false);
    ctx.addressed(id, text);
  };

  el("copy-id").onclick = e => copyField(el("room-id"), e.currentTarget, "Copy ID");
  el("copy-link").onclick = e => copyField(el("room-link"), e.currentTarget, "Copy link");

  for (const [type, label] of [...ACTIONS.open, ...ACTIONS.closed.slice(0, 1), ...ACTIONS.archived, DELETE]) {
    const b = button(label, () => ctx.edit(type), type === "room_delete" ? "danger" : "");
    b.dataset.action = type;
    el("work-actions").append(b);
  }
  function life(r) {
    const types = roomActions(r, ctx.supports).map(([type]) => type);
    for (const b of el("work-actions").children) {
      b.hidden = !types.includes(b.dataset.action);
      b.disabled = ctx.locked();
    }
    el("work-life").textContent = { open: "Close a room when the work is done. It keeps its history and can be reopened.",
      closed: "Closed. The history is read only until you reopen it.", archived: "Archived. Restore moves it back to Closed." }[statusOf(r)];
    el("work-life").hidden = !ctx.supports("room_close");
  }

  function render(opening = false) {
    confirmLink();
    const r = ctx.room();
    el("show-work").setAttribute("aria-expanded", String(!panel.hidden));
    if (!r) panel.hidden = true;
    const stay = looked === r?.id;
    if (panel.hidden || !stay) left();
    badge(r);
    if (panel.hidden) return;
    if (stay && reports.panel() === "details") steady(() => draw(r));
    else draw(r);
    if (!opening) look(r);
  }
  function draw(r) {
    const changed = news(r);
    tell(r, changed);
    const open = statusOf(r) === "open", known = r.revision !== undefined, d = draft();
    el("work-old").hidden = ctx.supports("room_update") || !ctx.online();
    const purpose = r.purpose && r.purpose !== "general" && PURPOSES[r.purpose];
    el("work-type").textContent = [purpose, !open && (statusOf(r) === "closed" ? "Closed" : "Archived")].filter(Boolean).join(" · ");
    const editing = open && !!d;
    form.hidden = !editing;
    el("work-view").hidden = editing || !known;
    if (editing) {
      if (formKey !== r.id || shownRoom !== d) fill();
      formKey = r.id;
      el("work-brief-label").textContent = briefName(r.purpose);
      tools();
    } else if (known) view(r, changed.fields);
    shownRoom = d;
    el("work-empty").hidden = !!el("work-facts").childElementCount;
    el("work-empty").textContent = open && ctx.supports("room_update") ? "Add a brief, intent, current summary or next steps." : "No details were saved.";
    el("work-edit").hidden = !open;
    el("work-edit").disabled = !ctx.supports("room_update");
    el("work-kept").hidden = open || !d;
    copies(r);
    statements.render(r, changed.members);
    reports.render(r);
    live(r);
    brief(r);
    if (el("room-id").value !== r.id) {
      el("room-id").value = r.id;
      el("room-link").value = roomLink(r.id);
    }
    life(r);
  }
  function close(focus = true) {
    if (panel.hidden) return;
    look(ctx.room());
    panel.hidden = true;
    reports.close();
    render();
    ctx.closed(focus);
    if (focus) el("show-work").focus({ preventScroll: true });
  }
  el("close-work").onclick = () => close();
  panel.addEventListener("keydown", e => {
    if (e.key === "Escape" && !e.isComposing) {
      e.preventDefault();
      if (!reports.back()) close();
    }
  });
  return {
    render, close, edit,
    isOpen: () => !panel.hidden,
    panel: reports.panel,
    open(destination) {
      panel.hidden = false;
      render(true);
      reports.open(destination);
      look(ctx.room());
    },
    machines: next => place.machines(next),
    // A new snapshot. Edits of a deleted room go with it.
    follow(rooms) {
      for (const id of drafts.keys()) if (!rooms.some(r => r.id === id)) drafts.delete(id);
      for (const r of rooms) follow(r);
      seen.follow(rooms);
      reports.forget(new Set(rooms.map(r => r.id)));
    },
  };
}
