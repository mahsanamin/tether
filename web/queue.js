// Messages waiting for a busy agent. The server owns the order. This only
// describes it, so a reload shows the same positions.
export const queueOf = a => a?.queue || [];
// The server's bound for one agent.
export const LIMIT = 20;
export const heldOf = a => a?.queue_hold ? queueOf(a).length : 0;
export const fullOf = a => queueOf(a).length >= LIMIT;
const place = i => i === 0 ? "next" : "#" + (i + 1);

// What happened to one owner message for each agent it was addressed to.
export function queueNotes(m, r) {
  const notes = [];
  for (const a of r.agents) {
    const i = queueOf(a).findIndex(e => e.message_id === m.id);
    if (i >= 0) notes.push("Queued for @" + a.name + " · " + place(i) + (a.queue_hold ? " · held" : a.state === "question" ? " · after its question" : a.paused ? " · paused" : ""));
    else if (m.withdrawn?.includes(a.id)) notes.push("Not sent to @" + a.name);
  }
  return notes;
}

// Why a new message cannot start at once for this agent, or "" when it can.
// `state` is what the page shows, which knows about offline machines.
export function nowProblem(a, state) {
  const name = "@" + a.name;
  if (a.paused) return "Resume " + name + " first.";
  if (state === "offline") return name + " is offline.";
  if (a.state === "stopped") return "Start " + name + " first.";
  if (a.state === "question") return "Reply to " + name + "'s question first.";
  if (a.state === "unconfirmed") return name + " has unconfirmed delivery. Check the project first.";
  if (["working", "waiting"].includes(a.state)) return name + " is busy. Wait for it to finish.";
  if (queueOf(a).length && !a.queue_hold) return name + " still has a queue to run.";
  return "";
}

const count = n => n + " message" + (n === 1 ? "" : "s");
// The saved hold reasons, said in passing. Any other reason is quoted whole.
const AFTER = {
  "The machine disconnected.": "after a disconnect",
  "The last turn failed.": "after a failed turn",
  "The agent was stopped.": "after a stop",
  "Tether restarted.": "after a restart",
  "The room was closed.": "after the room was closed",
};

// Said before Send, for every chosen agent that will not take it right away.
// `problem` is what stops Send now, or null when this server cannot offer it.
export function queueHint(to, problem = null) {
  return to.filter(a => !a.sessionMember).map(a => {
    const waiting = queueOf(a).length, busy = ["working", "waiting"].includes(a.state);
    if (!waiting && !busy) return "";
    const name = "@" + a.name, full = fullOf(a);
    if (a.queue_hold) {
      const after = AFTER[a.queue_hold];
      const held = name + " has " + count(waiting) + " on hold" + (after ? " " + after + "." : ". " + a.queue_hold);
      if (problem === "") return held + (a.queue_away || a.queue_hold === "The last turn failed."
        ? " Send now sends this message first. The held ones follow if it succeeds."
        : " Send now sends only this message.");
      const limit = full ? " The queue is full." : " Send adds this as #" + (waiting + 1) + ".";
      return held + limit + (problem ? " " + problem : " Run or remove them in Agents.");
    }
    if (full) return name + "'s queue is full (" + count(waiting) + " waiting). Wait for one to start, or remove one.";
    const why = a.state === "question" ? "Reply to " + name + "'s question to continue its queue."
      : busy ? name + " is busy." : name + " has queued messages.";
    return why + " This message queues " + (waiting ? "as #" + (waiting + 1) : "next") + ".";
  }).filter(Boolean).join(" ");
}
