// What the provider's CLI reported for an agent's last accepted reply. The
// server keeps it on that one agent. Each count is shown as reported: nothing
// is added up, filled in, priced or compared with an account.
import { providerName } from "./agents.js?v=101";
import { isUuid } from "./links.js?v=101";
import { node } from "./dom.js?v=101";
import { sender } from "./turns.js?v=101";

const SHARED = { input_tokens: "Input", output_tokens: "Output" };
const FIELDS = {
  codex: { ...SHARED, cached_input_tokens: "Cached input", reasoning_output_tokens: "Reasoning output" },
  claude: { ...SHARED, cache_read_input_tokens: "Cache read", cache_creation_input_tokens: "Cache write" },
};
const LIFETIMES = { ephemeral_5m_input_tokens: "5 minute cache write", ephemeral_1h_input_tokens: "1 hour cache write" };

const within = (n, max) => typeof n === "number" && n >= 0 && n <= max;
const counts = (source, labels) => Object.entries(labels)
  .filter(([key]) => Number.isInteger(source?.[key]) && within(source[key], 1e9))
  .map(([key, label]) => [key, label, source[key].toLocaleString()]);
function dollars(n) {
  if (n > 0 && n < 0.0001) return "Under USD 0.0001";
  return "USD " + n.toLocaleString([], { minimumFractionDigits: 2, maximumFractionDigits: 4 });
}
// The reported fields as [key, label, text], or none if the reading is unusable.
function measured(a) {
  const u = a.usage, labels = Object.hasOwn(FIELDS, a.provider) && FIELDS[a.provider];
  if (!labels || !isUuid(u.message_id) || typeof u.at !== "string" || isNaN(new Date(u.at))) return [];
  const rows = counts(u, labels);
  if (a.provider === "claude") {
    rows.push(...counts(u.cache_creation, LIFETIMES));
    if (within(u.estimated_cost_usd, 1e6)) rows.push(["estimated_cost_usd", "CLI cost estimate", dollars(u.estimated_cost_usd) + ", not a charge"]);
  }
  return rows;
}
// Was this agent asked again after the reply? A reply that is no longer kept
// is older than every kept message. The state covers a request that is gone.
function askedAgain(a, messages) {
  const reply = messages.findIndex(m => m.id === a.usage.message_id);
  return ["working", "waiting", "error", "unconfirmed"].includes(a.state)
    || messages.slice(reply + 1).some(m => sender(m).kind === "owner" && m.agent_id === a.id);
}

// The reading for the details of agent a, or null when the server sent none.
export function usageOf(a, messages) {
  if (a.usage == null) return null;
  const box = node("section", null, "agent-usage"), scope = node("div", null, "usage-scope"), rows = measured(a);
  box.setAttribute("aria-label", "Last reply usage of @" + a.name);
  scope.append(node("strong", "Last reply usage"));
  box.append(scope);
  if (!rows.length) {
    box.append(node("div", "Unknown. The reading could not be used.", "usage-unknown"));
    return box;
  }
  const at = new Date(a.usage.at), time = node("time", at.toLocaleString([], { day: "numeric", month: "short", hour: "numeric", minute: "2-digit",
    ...(at.getFullYear() !== new Date().getFullYear() && { year: "numeric" }) }));
  time.dateTime = a.usage.at;
  scope.append(node("span", providerName(a.provider) + " · "), time);
  if (askedAgain(a, messages)) box.append(node("div", ["working", "waiting"].includes(a.state)
    ? "From before the current turn, which has no reading yet." : "From before the latest attempt, which has no reading.", "usage-older"));
  const list = node("dl");
  for (const [key, label, text] of rows) {
    const value = node("dd", text);
    value.dataset.field = key;
    list.append(node("dt", label), value);
  }
  box.append(list, node("div", "Token counts for that reply only, not your account's remaining quota."));
  return box;
}
