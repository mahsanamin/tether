// Messages waiting for a busy agent. The server owns the order. This only
// describes it, so a reload shows the same positions.
export const queueOf = a => a?.queue || [];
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

// Said before Send, for every chosen agent that will not take it right away.
export function queueHint(to) {
  return to.filter(a => !a.sessionMember).map(a => {
    const waiting = queueOf(a).length, busy = ["working", "waiting"].includes(a.state);
    if (!waiting && !busy) return "";
    const why = a.queue_hold ? "@" + a.name + "'s queue is held. Run it from Agents."
      : a.state === "question" ? "Reply to @" + a.name + "'s question to continue its queue."
      : busy ? "@" + a.name + " is busy." : "@" + a.name + " has queued messages.";
    return why + " This message queues " + (waiting ? "as #" + (waiting + 1) : "next") + ".";
  }).filter(Boolean).join(" ");
}
