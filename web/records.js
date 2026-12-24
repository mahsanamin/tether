// What the server recorded about invited sessions, put into words: how their
// agent suggestions were decided and what they have not read yet. People and
// agents are matched by id, because a name can be used again. Nothing here is
// a request, and nothing is guessed about whether a session is running. The one
// live fact is an open wait, which holds only while this page is connected.
import { providerName } from "./agents.js?v=58";
import { sender } from "./turns.js?v=58";

const count = (n, what) => n + " " + what + (n === 1 ? "" : "s");
const alike = (a, b) => a.toLowerCase() === b.toLowerCase();
const known = (name, provider) => name + " · " + providerName(provider);

// The session that asked. It may be gone, and its name may be someone else's.
function asker(r, d) {
  const members = r.members || [], now = members.find(m => m.id === d.member_id);
  if (now) return now.name;
  return d.member_name + (members.some(m => alike(m.name, d.member_name)) ? " (an earlier session)" : " (no longer here)");
}
// One earlier decision: { outcome, title, state, lines, agent }. agent is the id
// of the approved agent while that same agent is still in the room.
export function decided(r, d) {
  const by = "Suggested by " + asker(r, d), asked = known(d.suggested_name, d.suggested_provider), made = d.agent;
  if (d.decision === "approved" && made) {
    const title = known("@" + made.name, made.provider), here = r.agents.find(a => a.id === made.id);
    const changed = made.name !== d.suggested_name || made.provider !== d.suggested_provider;
    const lines = [by + (changed ? " as " + asked : "") + "."];
    if (!here) lines.push("This agent was removed later." + (r.agents.some(a => alike(a.name, made.name)) ? " Another agent has its name now." : ""));
    else if (here.name !== made.name) lines.push("Now called @" + here.name + ".");
    return { outcome: "approved", title, state: "Approved", lines, agent: here?.id };
  }
  const why = { revocation: "Its access was revoked before you decided.", departure: "The session left the room before you decided." };
  const [outcome, state, more] = {
    approved: ["approved", "Approved"],
    rejected: ["rejected", "Rejected", "No agent was added."],
    withdrawn: ["withdrawn", "Withdrawn", why[d.withdrawn_by] || "It ended before you decided."],
  }[d.decision] || ["other", "Not pending"];
  return { outcome, title: asked, state, lines: [by + ".", ...(more ? [more] : [])] };
}

// What a joined session has not read: { text, message, label }. message is a
// kept message to look at, and label says which one it is.
export function unread(r, m, when) {
  const kept = id => r.messages.find(item => item.id === id), last = kept(m.read_id);
  const lead = !m.read_id ? "Has not read anything yet." : !last ? "Last read a message that is no longer kept." : "";
  const found = r.member_progress?.find(p => p.member_id === m.id);
  if (found) {
    const first = kept(found.oldest_unread_id);
    if (!found.unread) return { text: lead || "No unread messages." };
    return { text: [lead, count(found.unread, "unread message") + (first ? ", oldest from " + when(first.at) : "") + "."].filter(Boolean).join(" "),
      message: first?.id, label: "Go to oldest unread" };
  }
  // An older server sends only the last read id, so count no more than that shows.
  if (!m.read_id) return { text: lead, message: kept(m.start_from)?.id, label: "Go to where it starts" };
  if (!last) return { text: lead, message: r.messages[0]?.id, label: "Go to oldest kept message" };
  const newer = r.messages.slice(r.messages.indexOf(last) + 1).filter(item => sender(item).id !== m.id);
  return newer.length ? { text: "Last read " + when(last.at) + " message, " + newer.length + " newer.", message: newer[0].id, label: "Go to first newer message" }
    : { text: "Has read everything so far." };
}

// The foreground wait a joined session has open: { state, text }. It says what
// the wait asked for, never that the session is running, reading or replying.
export function openWait(r, m, online) {
  if (!online) return { state: "offline", text: "Open waits are not known while offline." };
  const list = r.member_waits;
  if (list === undefined) return { state: "unknown", text: "This server does not report open waits." };
  const own = Array.isArray(list) ? list.filter(w => w?.member_id === m.id) : [];
  if (own.length === 1 && own[0].mode === "all") return { state: "all", text: "Open wait for any new post." };
  if (own.length === 1 && own[0].mode === "mentions") return { state: "mentions", text: "Open wait for @" + m.name + " mentions." };
  // Without a row for this session, only a list that is readable means none.
  if (!own.length && Array.isArray(list) && list.every(w => typeof w?.member_id === "string")) return { state: "none", text: "No open wait reported." };
  return { state: "unknown", text: "The wait report could not be read." };
}
