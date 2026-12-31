// Account limits each computer's own connector reports for its Codex and Claude
// Code sign-ins. Percentages are what is left. Nothing here fills a gap: a
// missing, old or reset reading is said to be missing, old or reset.
import { button, node } from "./dom.js?v=100";

const PROVIDERS = { codex: "Codex", claude: "Claude" };
const SOURCES = { codex: "Codex CLI", claude: "Claude Code" };
const PAGES = { codex: "https://chatgpt.com/codex/settings/usage", claude: "https://claude.ai/settings/usage" };
const WHY = {
  no_limits: "This sign-in reports no subscription limits. It may be signed out or use an API key.",
  signed_out: "Signed out. Sign in on that computer.",
  unsupported: "This CLI version cannot report limits. Update it on that computer.",
  missing_cli: "The CLI was not found on that computer.",
  profile_unavailable: "This connector does not offer that profile now.",
  disabled: "Turned off on that computer with TETHER_PROVIDERS.",
  error: "The CLI could not be read. Try Refresh.",
};
const OLD_AFTER = 600, POLL = 120000, KEY = "tether_quota_machine";

let ctx, supported = false, machines = null, pinned = "", focus = null, asked = 0;

const now = () => Date.now() / 1000;
const stored = () => { try { return localStorage.getItem(KEY) || ""; } catch { return ""; } };

export function leftText(used) {
  if (used >= 100) return "0%";
  const left = Math.floor(100 - used);
  return left < 1 ? "<1%" : left + "%";
}
// Details keep one decimal. Left is rounded down and used is its complement.
const tenths = used => Math.floor((100 - used) * 10 + 1e-6) / 10;
const exactLeft = used => used >= 100 ? "0%" : tenths(used) < 0.1 ? "<0.1%" : tenths(used) + "%";
const usedText = used => used >= 100 ? "100% used" : tenths(used) < 0.1 ? "over 99.9% used" : Math.round((100 - tenths(used)) * 10) / 10 + "% used";
const due = w => !!w.resets_at && w.resets_at <= now();
const level = used => used >= 100 ? "quota-empty" : used >= 90 ? "quota-low" : "";
const old = e => e.status === "stale" || !e.read_at || now() - e.read_at > OLD_AFTER;
const kind = w => (w.group === "session" ? "Session" : w.group === "weekly" ? "Weekly" : "Limit") + (w.name ? " · " + w.name : "");
function span(w) {
  if (!w.minutes) return "";
  return w.minutes % 1440 === 0 ? w.minutes / 1440 + " day window" : w.minutes % 60 === 0 ? w.minutes / 60 + " hour window" : w.minutes + " minute window";
}
const ago = seconds => seconds < 60 ? "just now" : duration(seconds) + " ago";
function duration(seconds) {
  const m = Math.max(1, Math.round(seconds / 60)), d = Math.floor(m / 1440), h = Math.floor(m % 1440 / 60);
  return d ? d + " d " + h + " h" : h ? h + " h " + m % 60 + " min" : m + " min";
}
export const exact = at => new Date(at * 1000).toLocaleString([], { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZoneName: "short" });

// One account on one computer. There is no fallback to another of either.
function account(machine, provider, profile) {
  const m = machines?.find(m => m.name === machine);
  if (!m) return { why: machines ? machine + " is offline." : "Reading…", short: machines ? "offline" : "…" };
  if (!m.supported) return { why: "Update Tether on " + machine + " to see its limits: run tether update there and restart its connector. Pair a paired computer again.", short: "update" };
  if (!m.entries) return { why: "Reading…", short: "…" };
  const entry = m.entries.find(e => e.provider === provider && e.profile === profile);
  if (!entry) return { why: machine + " reported nothing for this account.", short: "n/a" };
  if (!entry.windows) return { entry, why: WHY[entry.status] || WHY.error, short: "n/a" };
  if (!entry.windows.length) return { entry, why: "The provider reported no limit windows.", short: "n/a" };
  return { entry };
}
// The limits of the whole account, plus any model limit that has run out.
const headline = entry => entry.windows.filter(w => !w.name || w.used >= 100);
const word = w => w.group === "session" ? "session" : w.group === "weekly" ? "week" : "limit";
const value = w => due(w) ? "?" : leftText(w.used);
function tightest(entry) {
  const rows = headline(entry).filter(w => !due(w));
  return rows.sort((a, b) => b.used - a.used)[0];
}
function summary(entry) {
  if (entry.blocked) return "limit reached";
  const rows = headline(entry).map(w => (w.group === "session" ? "session " : w.group === "weekly" ? "week " : "") + value(w) + (w.name ? " " + w.name : ""));
  return (rows.join(" · ") || "n/a") + " left" + (old(entry) ? " (old)" : "");
}
const worst = entry => entry.blocked ? "quota-empty" : level(Math.max(0, ...headline(entry).filter(w => !due(w)).map(w => w.used)));

// A joined session's account is never verified. The user may say which of the
// computer's reported profiles to show beside it, remembered in this browser.
const pickKey = member => "tether_quota_session_" + member;
function picked(member) { try { return localStorage.getItem(pickKey(member)) || ""; } catch { return ""; } }
const named = (machine, provider) => (machines?.find(m => m.name === machine)?.entries || [])
  .filter(e => e.provider === provider && e.profile).map(e => e.profile);
const reference = profile => profile ? "Profile " + profile + " (your pick)" : "Machine default";

// The computer the top bar speaks for: a pick, else the open terminal's, else
// the server's own. With several and none of those, the user picks.
function chosen() {
  if (pinned) return pinned;
  return ctx.terminal() || machines?.find(m => m.here)?.name || (machines?.length === 1 ? machines[0].name : "");
}

function drawChip() {
  const chip = document.getElementById("quota-open");
  if (!chip) return;
  chip.hidden = !supported;
  if (!supported) return;
  const name = chosen();
  const full = [], short = [];
  let state = "", least = null;
  for (const provider of name ? Object.keys(PROVIDERS) : []) {
    const a = account(name, provider, "");
    if (a.why) {
      // A provider that computer does not have takes no room.
      if (["disabled", "missing_cli"].includes(a.entry?.status)) continue;
      full.push(node("span", PROVIDERS[provider] + " " + a.short));
      short.push(node("span", PROVIDERS[provider] + " " + a.short));
      continue;
    }
    const tone = worst(a.entry), tight = tightest(a.entry);
    full.push(node("span", PROVIDERS[provider] + " " + summary(a.entry), tone));
    const lowest = a.entry.blocked ? "limit reached" : tight ? (tight.name || word(tight)) + " " + leftText(tight.used) + " left" : "unknown";
    short.push(node("span", PROVIDERS[provider] + " " + lowest + (old(a.entry) ? " old" : ""), tone));
    if (tone === "quota-empty" || tone && state !== "quota-empty") state = tone;
    const used = a.entry.blocked ? 100 : tight?.used;
    if (used != null && !(least?.used >= used)) least = { provider, used, tone, old: old(a.entry) };
  }
  const label = name || (machines?.length ? "choose computer" : "no computer");
  chip.dataset.state = state;
  chip.querySelector(".quota-where").textContent = label;
  chip.querySelector(".quota-full").replaceChildren(...full);
  chip.querySelector(".quota-short").replaceChildren(...short.length ? short : [node("span", "Limits")]);
  chip.classList.remove("compact");
  // Crowded phone headers have room for the one limit closest to running out.
  chip.querySelector(".quota-tiny").replaceChildren(...least
    ? [node("span", PROVIDERS[least.provider]), node("span", leftText(least.used) + " left" + (least.old ? " old" : ""), least.tone)]
    : [node("span", "Limits")]);
  chip.title = "Account limits left on " + label;
  chip.setAttribute("aria-label", chip.title + ": " + (full.map(n => n.textContent).join(", ") || "none yet"));
  // Never cut a number off: a bar too narrow for both limits shows the short form.
  const wide = chip.querySelector(".quota-full");
  if (wide.scrollWidth > wide.clientWidth) chip.classList.add("compact");
}

function windowRow(w) {
  const row = node("div", null, "quota-window " + (due(w) ? "" : level(w.used)));
  const head = node("div", null, "quota-line");
  head.append(node("strong", kind(w)), node("b", due(w) ? "Unknown" : exactLeft(w.used) + " left"));
  row.append(head);
  if (!due(w)) {
    const bar = node("progress");
    bar.max = 100;
    bar.value = Math.max(0, 100 - w.used);
    bar.setAttribute("aria-label", kind(w) + " left");
    row.append(bar);
  }
  row.append(node("small", [due(w) ? "Was " + usedText(w.used) + " before its reset" : usedText(w.used), span(w)].filter(Boolean).join(" · ")));
  row.append(node("small", !w.resets_at ? "Reset time not reported"
    : due(w) ? "Reset was due " + exact(w.resets_at) + ". Refresh for the new reading."
    : "Resets " + exact(w.resets_at) + " · in " + duration(w.resets_at - now())));
  return row;
}
function officialPage(provider) {
  const a = node("a", "Official " + PROVIDERS[provider] + " usage page");
  a.href = PAGES[provider];
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  return a;
}
function resetsLine(provider, resets) {
  const line = node("p", null, "quota-resets");
  if (!resets) line.append("Free resets: unknown. " + PROVIDERS[provider] + " does not report them here. ");
  else {
    const n = resets.available;
    line.append("Free resets: " + (n ? n + " available" : "none available") + ". ");
    if (resets.expires_at.length) line.append("Expiry: " + resets.expires_at.map(exact).join(", ") + ". ");
  }
  return line;
}
function section(machine, provider, profile) {
  const box = node("section", null, "quota-account"), a = account(machine, provider, profile);
  box.dataset.account = provider + "/" + profile;
  box.append(node("h3", PROVIDERS[provider] + (provider === "claude" ? profile ? " · profile " + profile : " · connector's default sign-in" : "")));
  if (a.why) box.append(node("p", a.why, "quota-why"));
  else {
    const e = a.entry;
    if (e.blocked) box.append(node("p", "The provider is refusing ordinary usage now, whatever the percentages below say.", "quota-why quota-empty"));
    if (old(e)) box.append(node("p", e.status === "stale" ? "Old reading. The last attempt to read failed." : "Old reading.", "quota-why"));
    box.append(...e.windows.map(windowRow), resetsLine(provider, e.resets));
    box.append(node("small", "Source: " + SOURCES[provider] + " on " + machine + (e.read_at ? " · read " + exact(e.read_at) + " (" + ago(now() - e.read_at) + ")" : "")));
  }
  box.append(officialPage(provider));
  return box;
}

function drawDialog() {
  const dialog = document.getElementById("quota-dialog");
  if (!dialog?.open) return;
  const select = document.getElementById("quota-machine"), body = document.getElementById("quota-body");
  const name = focus?.machine || chosen();
  const names = [...new Set([...(machines || []).map(m => m.name), ...[pinned, focus?.machine].filter(Boolean)])];
  const auto = ctx.terminal() || machines?.find(m => m.here)?.name;
  const choices = [new Option(auto ? "Automatic (" + auto + ")" : "Automatic", ""), ...names.map(n => new Option(n, n))];
  if (document.activeElement !== select) {
    select.replaceChildren(...choices);
    select.value = focus?.machine || pinned;
  }
  if (!name) return body.replaceChildren(node("p", machines?.length ? "Choose a computer above." : "No computer is connected."));
  const m = machines?.find(m => m.name === name);
  if (document.activeElement?.id === "quota-profile") return;
  let accounts = [["codex", ""], ["claude", ""],
    ...(m?.entries || []).filter(e => e.profile).map(e => [e.provider, e.profile])];
  // The account that was asked about comes first, listed or not.
  if (focus?.provider) {
    const first = [focus.provider, focus.profile || ""];
    accounts = [first, ...accounts.filter(([p, a]) => p !== first[0] || a !== first[1])];
  }
  // A computer that is offline or too old says so once.
  const whole = !m || !m.supported ? account(name, "codex", "").why : "";
  body.replaceChildren(...whole ? [node("p", whole, "quota-why")] : accounts.map(([p, a]) => section(name, p, a)));
  if (focus?.provider) body.querySelector(".quota-account")?.classList.add("picked");
  if (focus?.member && !whole) body.prepend(sessionChoice(name));
}
function sessionChoice(machine) {
  const box = node("div", null, "quota-session");
  box.append(node("p", "This session's own account is not verified. Shown first as a reference: " + reference(focus.profile).toLowerCase() + " on " + machine + ".", "quota-why"));
  const profiles = [...new Set([...named(machine, focus.provider), focus.profile].filter(Boolean))];
  if (!profiles.length) return box;
  const label = node("label", "Profile for this session "), select = node("select");
  select.id = "quota-profile";
  select.append(new Option("Machine default", ""), ...profiles.map(p => new Option(p, p)));
  select.value = focus.profile;
  select.onchange = () => {
    focus.profile = select.value;
    try { localStorage.setItem(pickKey(focus.member), select.value); } catch {}
    select.blur();
    drawQuota();
    document.getElementById("quota-body").scrollTop = 0;
  };
  label.append(select);
  box.append(label);
  return box;
}

function badgeText(el) {
  const { machine, provider, member } = el.dataset;
  const profile = member ? picked(member) : el.dataset.profile;
  el.hidden = !supported;
  if (!supported) return;
  if (!provider) {
    el.textContent = "Quota unknown: this session's account is not known" + (machine ? " · " + machine + " accounts" : "");
    return;
  }
  const a = account(machine, provider, profile);
  const why = a.why && (a.short === "n/a" ? "unavailable" : a.short === "update" ? "update Tether on " + machine : a.short);
  el.textContent = (member ? reference(profile) + " · " : "Quota: ") + (why || summary(a.entry));
  el.dataset.state = a.why ? "" : worst(a.entry);
  el.title = PROVIDERS[provider] + " on " + machine + (profile ? ", profile " + profile : "")
    + (member ? ". A reference, not verified as this session's account." : "");
}
function badge(machine, provider, profile, member = "") {
  // An older server has no readings, so its pages gain no extra control.
  if (!supported) return null;
  const b = button("", () => open({ machine, provider, member, profile: member ? picked(member) : profile }), "quota-badge");
  Object.assign(b.dataset, { machine, provider, profile, member });
  if (!machine) b.disabled = true;
  badgeText(b);
  return b;
}
// The limits of the account this agent's turns use.
export const quotaBadge = a => badge(a.machine, a.provider, a.provider === "claude" ? a.claude_profile || "" : "");
// A joined session may be signed in as anyone. With a known computer and CLI
// that computer's limits are shown as a labelled reference, else nothing.
export const quotaSession = (machine, provider, member) => machine && member && Object.hasOwn(PROVIDERS, provider)
  ? badge(machine, provider, "", member) : badge(machine || "", "", "");

export function drawQuota() {
  if (!ctx) return;
  drawChip();
  drawDialog();
  document.querySelectorAll(".quota-badge").forEach(badgeText);
}
function ask(refresh) {
  if (!supported || document.hidden) return;
  asked = Date.now();
  ctx.send("term_quota_get", { refresh });
}
function open(target) {
  const dialog = document.getElementById("quota-dialog");
  focus = target || null;
  if (!dialog.open) dialog.showModal();
  drawDialog();
  document.getElementById("quota-body").scrollTop = 0;
  ask(true);
}

export function createQuota({ send, terminal }) {
  ctx = { send, terminal };
  pinned = stored();
  const dialog = document.getElementById("quota-dialog");
  document.getElementById("quota-open").onclick = () => open();
  document.getElementById("quota-close").onclick = () => dialog.close();
  document.getElementById("quota-refresh").onclick = () => ask(true);
  dialog.onclose = () => { focus = null; };
  dialog.onclick = event => { if (event.target === dialog) dialog.close(); };
  document.getElementById("quota-machine").onchange = event => {
    pinned = event.target.value;
    focus = null;
    try { localStorage.setItem(KEY, pinned); } catch {}
    event.target.blur();
    drawQuota();
    document.getElementById("quota-body").scrollTop = 0;
  };
  addEventListener("resize", drawQuota);
  setInterval(() => ask(false), POLL);
  setInterval(() => { if (!document.hidden) drawQuota(); }, 30000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) { drawQuota(); ask(false); } });
  return {
    // Only a server that says it relays limits is ever asked for them.
    welcome(offered) {
      supported = offered === true;
      drawQuota();
      ask(false);
    },
    frame(payload) {
      machines = payload.machines || [];
      // A computer that just connected has not been asked yet.
      if (machines.some(m => m.supported && !m.entries) && Date.now() - asked > 10000) ask(false);
      drawQuota();
    },
    // A computer connecting or leaving without this feature sends no reading.
    computers(list) {
      if (supported && machines && list.map(m => m.name).sort().join() !== machines.map(m => m.name).sort().join()) ask(false);
    },
    reset() {
      machines = null;
      drawQuota();
    },
  };
}
