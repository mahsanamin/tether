// Add agent, starting from an agent of another room. Only the settings below
// are copied into the form for review. Nothing links the two agents, and the
// source room is never changed.
import { providerName, searchable } from "./agents.js?v=100";
import { el, same } from "./dom.js?v=100";
import { roomTag, statusOf } from "./roomlist.js?v=100";

const SETTINGS = ["name", "machine", "project", "provider", "model", "claude_profile", "role", "icon", "color"];
const settings = a => Object.fromEntries(SETTINGS.map(k => [k, a[k] || ""]));

// ctx: rooms(), room() the agent is added to, supported() when the server can
// limit history, start(settings) to fill the form or empty it, changed().
export function createReuse(form, ctx) {
  const select = form.elements.reuse, picker = searchable(select, "agents"), box = el("reuse-box");
  // The chosen agent by id, with the settings as they were copied.
  let from = null;

  const sources = () => ctx.supported() ? ctx.rooms().filter(r => r.id !== ctx.room()?.id && r.agents.some(a => a.kind !== "terminal")) : [];
  const find = () => {
    const r = ctx.rooms().find(item => item.id === from.room), a = r?.agents.find(item => item.id === from.agent);
    return a ? [r, a] : null;
  };
  const place = r => "“" + r.title + "”" + (roomTag(r, ctx.rooms()) && " (" + roomTag(r, ctx.rooms()) + ")");

  function list() {
    const order = ["open", "closed", "archived"];
    const items = sources().sort((a, b) => order.indexOf(statusOf(a)) - order.indexOf(statusOf(b))).flatMap(r => {
      const status = { closed: "Closed", archived: "Archived" }[statusOf(r)];
      const group = [r.title, roomTag(r, ctx.rooms()), status].filter(Boolean).join(" · ");
      return r.agents.filter(a => a.kind !== "terminal").map(a => {
        const label = "@" + a.name + " · " + providerName(a.provider) + " · " + a.project + " on " + a.machine;
        return { value: JSON.stringify([r.id, a.id]), label, group, find: label + " " + group };
      });
    });
    const value = from ? JSON.stringify([from.room, from.agent]) : "";
    picker.set([{ value: "", label: "Do not copy an agent" }, ...items], items.some(i => i.value === value) ? value : "");
  }
  function take([room, agent]) {
    from = { room, agent };
    const [r, a] = find() || [];
    if (!a) from = null;
    else {
      from.copied = settings(a);
      from.where = place(r);
    }
    ctx.start(from?.copied);
    ctx.changed();
  }
  select.onchange = () => take(select.value ? JSON.parse(select.value) : []);
  el("reuse-again").onclick = () => {
    take([from.room, from.agent]);
    form.elements.machine.focus();
  };
  // The draft stands on its own from here. The source is not followed again.
  el("reuse-keep").onclick = () => {
    from.kept = true;
    ctx.changed();
    form.elements.machine.focus();
  };

  return {
    offered: () => !!from || sources().length > 0,
    reset() {
      from = null;
      box.open = false;
      picker.clear();
    },
    // Follow the source. Returns what has to be decided before saving.
    follow() {
      list();
      const now = from && find();
      if (now) from.where = place(now[0]);
      const state = !from ? "" : from.kept ? "kept" : !now ? "gone" : same(settings(now[1]), from.copied) ? "copied" : "changed";
      const name = from && "@" + from.copied.name + " in " + from.where;
      const text = !from ? "" : {
        copied: "Copied from " + name + ". Check every setting below. It starts read only and reads only what is written after it joins.",
        kept: "Copied from " + name + " earlier. Changes there no longer matter here.",
        changed: name + " was changed in another browser. Your draft still has the earlier settings.",
        gone: name + " is not there any more. Your draft still has its settings.",
      }[state];
      const note = el("reuse-from");
      if (note.textContent !== text) note.textContent = text;
      note.hidden = !from;
      note.dataset.state = state;
      el("reuse-choice").hidden = !["changed", "gone"].includes(state);
      el("reuse-again").hidden = state !== "changed";
      return ["changed", "gone"].includes(state) ? "Choose what to do with the copied settings first." : "";
    },
  };
}
