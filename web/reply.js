// A reply prepared from chosen messages of one room, to copy and use somewhere
// else. It lives in this tab only, by room id, apart from the message box. It
// never posts, sends, asks an agent or saves anything.
import { button, el, node } from "./dom.js?v=101";
import { copyText } from "./links.js?v=101";
import { KEPT, said, writers } from "./reports.js?v=101";
import { roomTag } from "./roomlist.js?v=101";
import { excerpt, sender, splitQuote, tidy } from "./turns.js?v=101";

const LIMIT = 100000; // characters in a draft, more than any one message holds
const GAP = "\n\n";
const amount = n => n.toLocaleString("en-US");
const plural = n => n + (n === 1 ? " message" : " messages");

// The own words of a message, without files, the quote that Reply added or
// control characters. hints says what was left out.
function read(m) {
  const whole = m.text.replace(/\r\n?/g, "\n"), split = splitQuote(whole), own = split?.text ?? whole, text = tidy(own);
  return { text: text.trim() ? text : "", hints: [split && "The quoted message is left out.", text !== own && "Hidden control characters are left out."].filter(Boolean).join(" ") };
}
const version = m => JSON.stringify([m.text, m.author, sender(m), m.at]);
const find = (r, id) => r.messages.find(m => m.id === id);
const compose = d => d.sources.map(s => s.text).join(GAP);

// What became of a chosen message. due: the owner has not decided about it yet.
function check(s, r) {
  const now = find(r, s.id), key = now ? version(now) : "gone", state = !now ? "gone" : key === s.version ? "ok" : "changed";
  return { now, key, state, due: state !== "ok" && s.accepted !== key };
}
// How the selection differs from the one the text was made from.
function drift(d) {
  const ids = new Set(d.sources.map(s => s.id));
  return { added: d.sources.filter(s => d.used.get(s.id) !== s.text), removed: [...d.used.keys()].filter(id => !ids.has(id)) };
}
const pending = d => {
  const { added, removed } = drift(d);
  return added.length + removed.length > 0;
};

// ctx: room(), rooms(), online(), open(target) to show a message, notice(text)
// for a refusal outside the panel, opening() before the panel shows, changed()
// after the selection changed.
export function createReply(ctx) {
  const panel = el("reply-review"), bar = el("reply-bar"), field = el("reply-text"), list = el("reply-list"), chosen = el("reply-sources");
  // Room id to { sources, text, built, used }. built is the text made from the
  // selection last time and used the words in it, so an edit is never replaced.
  const drafts = new Map(), rows = new Map();
  let shown = null, sourcesKey, listKey, conflictKey;
  const current = () => drafts.get(ctx.room()?.id);
  const put = (id, text) => { if (el(id).textContent !== text) el(id).textContent = text; };

  function ensure(id) {
    if (!drafts.has(id)) drafts.set(id, { sources: [], text: "", built: "", used: new Map() });
    return drafts.get(id);
  }
  const drop = (id, d) => { if (!d.sources.length && !d.text) drafts.delete(id); };
  function settle(d, text) {
    d.text = text;
    d.used = new Map(d.sources.map(s => [s.id, s.text]));
  }
  function changed(id, d) {
    if (d.text === d.built) {
      d.built = compose(d);
      settle(d, d.built);
    }
    drop(id, d);
    say("");
    ctx.changed();
    render();
  }
  function say(text) { put("reply-status", text); }
  function refuse(text) {
    if (panel.hidden) ctx.notice(text);
    else put("reply-error", text);
  }

  // ---------- the selection ----------
  function capture(r, m) {
    return { id: m.id, at: m.at, who: writers(r)[r.messages.indexOf(m)], ...read(m), version: version(m) };
  }
  // Whether the selection fits with this source in it. Nothing is ever cut.
  function fits(d, next) {
    const size = [...d.sources.filter(s => s.id !== next.id), next].reduce((n, s) => n + s.text.length + GAP.length, -GAP.length);
    if (size <= LIMIT) return true;
    refuse("This message does not fit. The selection would have " + amount(size) + " characters, and a reply draft holds " + amount(LIMIT) + ". Nothing was added or cut.");
    return false;
  }
  function toggle(id) {
    const r = ctx.room(), m = r && find(r, id);
    if (!m) return;
    const d = ensure(r.id), at = d.sources.findIndex(s => s.id === id);
    put("reply-error", "");
    if (at >= 0) d.sources.splice(at, 1);
    else {
      const next = capture(r, m), order = id => r.messages.findIndex(o => o.id === id);
      if (!next.text || !fits(d, next)) {
        drop(r.id, d);
        return render();
      }
      const after = d.sources.findIndex(s => order(s.id) > order(id));
      d.sources.splice(after < 0 ? d.sources.length : after, 0, next);
    }
    changed(r.id, d);
  }
  function act(id, what) {
    const r = ctx.room(), d = current(), s = d?.sources.find(o => o.id === id);
    if (!s) return;
    const { now, key } = check(s, r), at = d.sources.indexOf(s);
    if (what === "see") return ctx.open({ room: r.id, message: id });
    put("reply-error", "");
    if (what === "remove") d.sources.splice(at, 1);
    else if (what === "keep") s.accepted = key;
    else {
      const next = now && capture(r, now);
      if (!next?.text || !fits(d, next)) return render();
      d.sources[at] = next;
    }
    changed(r.id, d);
    const left = chosen.children[Math.min(at, chosen.children.length - 1)];
    (left?.querySelector(what === "remove" ? "[data-act=remove]" : "[data-act=see]:enabled,[data-act=remove]") || el("reply-title")).focus({ preventScroll: true });
  }

  // ---------- the panel ----------
  function byline(who, at) {
    const by = node("span", null, "report-by");
    by.append(node("bdi", who.name, "report-who"), ...(who.tag ? [node("span", who.tag, "report-tag")] : []), said(at));
    return by;
  }
  function sources(r, d) {
    const checks = d ? d.sources.map(s => [s, check(s, r)]) : [];
    const older = s => r.messages.length >= KEPT && !(new Date(r.messages[0].at) < new Date(s.at));
    const key = JSON.stringify([r.id, checks.map(([s, c]) => [s.id, s.version, s.accepted, c.key, older(s)])]);
    if (key === sourcesKey) return;
    sourcesKey = key;
    const focus = chosen.contains(document.activeElement) ? [document.activeElement.closest("li").dataset.message, document.activeElement.dataset.act] : null;
    chosen.replaceChildren(...checks.map(([s, { now, state, due }], i) => {
      const item = node("li"), head = node("div", null, "reply-head"), tools = node("div", null, "actions");
      item.dataset.message = s.id;
      item.dataset.state = state;
      head.append(node("span", String(i + 1), "reply-number"), byline(s.who, s.at));
      item.append(head, node("div", excerpt(s.text, 200), "reply-words"));
      if (s.hints) item.append(node("small", s.hints, "reply-hint"));
      const does = (what, label) => {
        const b = button(label, () => act(s.id, what));
        b.dataset.act = what;
        b.setAttribute("aria-label", label + ", message " + (i + 1) + " from " + s.who.name);
        tools.append(b);
        return b;
      };
      const fresh = state === "changed" ? read(now) : null;
      if (state !== "ok") {
        const what = state === "changed" ? "This message changed after you chose it." + (fresh.text ? "" : " It has no text now.")
          : older(s) ? "This message left the room's history, which keeps the latest " + KEPT + "." : "This message is no longer in the room.";
        item.append(node("p", what + (due ? "" : " Your copy is kept."), "reply-stale"));
        if (fresh?.text) item.append(node("div", "Now: " + excerpt(fresh.text, 200), "reply-words"));
        if (fresh?.text) does("renew", "Use the new text");
        if (due) does("keep", "Keep my copy");
      }
      does("see", "See message").disabled = !now;
      does("remove", "Remove");
      item.append(tools);
      return item;
    }));
    if (focus) {
      const item = [...chosen.children].find(li => li.dataset.message === focus[0]);
      (item?.querySelector("[data-act=" + focus[1] + "]:enabled") || item?.querySelector("[data-act=remove]") || el("reply-title")).focus({ preventScroll: true });
    }
  }
  // Every message with a checkbox. Rows stay in place, so new messages never
  // move the one about to be chosen.
  function choices(r, d) {
    if (!el("reply-more").open) return;
    const key = JSON.stringify([r.id, r.messages.map(m => [m.id, version(m)]), r.agents.map(a => [a.id, a.name]), r.members?.map(m => m.id)]);
    if (key !== listKey) {
      const people = writers(r), first = listKey === undefined, end = list.scrollHeight - list.scrollTop - list.clientHeight < 8;
      const held = [...list.children].find(row => row.offsetTop + row.offsetHeight > list.scrollTop), top = held && held.offsetTop - list.scrollTop;
      listKey = key;
      const next = r.messages.flatMap((m, i) => {
        if (!m.id) return [];
        const sig = JSON.stringify([version(m), people[i]]), old = rows.get(m.id);
        if (old?.sig === sig) return [[m.id, old]];
        const row = node("label"), box = node("input"), words = node("span", null, "reply-choice"), { text } = read(m);
        box.type = "checkbox";
        box.value = m.id;
        box.onchange = () => { if (shown === ctx.room()?.id) toggle(m.id); };
        words.append(byline(people[i], m.at), node("span", text ? excerpt(text, 160) : m.attachments?.length ? "Only files. Files are not added to a reply." : "No text of its own to add.", "reply-words"));
        row.append(box, words);
        return [[m.id, { sig, row, text }]];
      });
      const focus = list.contains(document.activeElement) ? document.activeElement.value : null;
      rows.clear();
      for (const [id, row] of next) rows.set(id, row);
      for (const old of [...list.children]) if (!next.some(([, { row }]) => row === old)) old.remove();
      next.forEach(([, { row }], i) => { if (list.children[i] !== row) list.insertBefore(row, list.children[i] || null); });
      if (focus && document.activeElement?.value !== focus) (rows.get(focus)?.row.firstChild || el("reply-title")).focus({ preventScroll: true });
      if (first || end) list.scrollTop = list.scrollHeight;
      else if (held?.isConnected) list.scrollTop = held.offsetTop - top;
    }
    for (const [id, { row, text }] of rows) {
      const box = row.firstChild;
      box.checked = !!d?.sources.some(s => s.id === id);
      box.disabled = !text && !box.checked; // one in the draft can always be taken out
    }
    el("reply-none").hidden = rows.size > 0;
  }
  function conflict(d) {
    const box = el("reply-conflict"), { added, removed } = d ? drift(d) : { added: [], removed: [] };
    box.hidden = !added.length && !removed.length;
    const key = JSON.stringify([added.map(s => s.id), removed]);
    if (key === conflictKey) return;
    conflictKey = key;
    put("reply-drift", box.hidden ? "" : "You edited this draft, so your text was left alone. " + [added.length && plural(added.length) + " added or updated since.",
      removed.length && plural(removed.length) + " removed since. That text may still be here."].filter(Boolean).join(" "));
    el("reply-append").hidden = !added.length;
  }
  // Why the draft cannot be copied now, or an empty string.
  function problem(r, d) {
    if (!d) return "";
    if (pending(d)) return "Choose what to do with your edited text before you copy.";
    const due = d.sources.filter(s => check(s, r).due).length;
    if (due) return plural(due) + " changed or left. Decide above before you copy.";
    return d.text.length > LIMIT ? "Over the limit by " + amount(d.text.length - LIMIT) + ". Shorten it to copy. Nothing was cut." : "";
  }
  function foot(r, d) {
    const why = problem(r, d);
    put("reply-count", amount(d?.text.length || 0) + " of " + amount(LIMIT) + " characters");
    put("reply-problem", why);
    if (why) say("");
    el("reply-copy").disabled = !!why || !d?.text.trim();
    el("reply-discard").disabled = !d;
    el("reply-clear").hidden = !d?.sources.length;
    if (!d) confirm(false);
    return why;
  }
  function render() {
    const r = ctx.room(), d = current();
    bar.hidden = !d;
    if (d) {
      const text = d.sources.length ? plural(d.sources.length) : "Your text, no messages";
      put("reply-bar-text", "Reply draft · " + text + (problem(r, d) ? " · Needs a check" : ""));
    }
    if (!panel.hidden && shown !== r?.id) hide(panel.contains(document.activeElement));
    el("reply-open").setAttribute("aria-expanded", String(!panel.hidden));
    if (panel.hidden) return;
    const tag = roomTag(r, ctx.rooms());
    put("reply-room", "From # " + r.title + (tag ? " · " + tag : ""));
    el("reply-note").hidden = ctx.online();
    sources(r, d);
    el("reply-empty").hidden = !!d?.sources.length;
    choices(r, d);
    conflict(d);
    // Only a change from here ever differs from what is in the box.
    if (field.value !== (d?.text || "")) field.value = d?.text || "";
    foot(r, d);
  }

  // ---------- opening and closing ----------
  function hide(refocus) {
    panel.hidden = true;
    confirm(false);
    el("reply-open").setAttribute("aria-expanded", "false");
    if (refocus) (bar.hidden ? el("history") : el("reply-open")).focus({ preventScroll: true });
  }
  function close(focus = true) {
    if (!panel.hidden) hide(focus);
  }
  function open() {
    const r = ctx.room();
    if (!r) return;
    ctx.opening();
    panel.hidden = false;
    if (shown !== r.id) {
      shown = r.id;
      sourcesKey = listKey = conflictKey = undefined;
      rows.clear();
      list.replaceChildren();
      el("reply-more").open = false;
    }
    put("reply-error", "");
    say("");
    render();
    panel.scrollTop = 0;
    el("reply-title").focus({ preventScroll: true });
  }
  function confirm(on) {
    el("reply-confirm").hidden = !on;
    el("reply-actions").hidden = on;
  }
  el("reply-open").onclick = () => panel.hidden ? open() : close();
  el("reply-close").onclick = () => close();
  el("reply-more").ontoggle = () => render();
  panel.addEventListener("keydown", e => {
    if (e.key !== "Escape" || e.isComposing) return;
    e.preventDefault();
    if (el("reply-confirm").hidden) return close();
    confirm(false);
    el("reply-discard").focus({ preventScroll: true });
  });

  // ---------- the text ----------
  field.oninput = () => {
    const r = ctx.room();
    if (shown !== r?.id) return;
    const d = ensure(r.id);
    d.text = field.value;
    drop(r.id, d);
    say("");
    render();
  };
  el("reply-clear").onclick = () => {
    const d = current();
    if (!d) return;
    d.sources = [];
    put("reply-error", "");
    changed(shown, d);
    el("reply-title").focus({ preventScroll: true });
  };
  function resolve(text) {
    const d = current();
    if (!d) return;
    settle(d, text(d));
    changed(shown, d);
    field.focus({ preventScroll: true });
  }
  el("reply-append").onclick = () => resolve(d => {
    const more = drift(d).added.map(s => s.text).join(GAP);
    return d.text.trim() ? d.text + (/\n\n$/.test(d.text) ? "" : d.text.endsWith("\n") ? "\n" : GAP) + more : more;
  });
  el("reply-keep").onclick = () => resolve(d => d.text);
  el("reply-replace").onclick = () => resolve(d => d.built = compose(d));
  el("reply-copy").onclick = async () => {
    const r = ctx.room(), d = current(), text = field.value;
    if (!d || !text.trim() || foot(r, d)) return;
    say("");
    const ok = await copyText(text);
    // The answer can be late. It only speaks about the draft it came from.
    if (panel.hidden || shown !== r.id || drafts.get(r.id) !== d) return;
    if (d.text !== text) return say(ok ? "Copied, without your latest edit." : "Not copied. Try again.");
    if (ok) return say("Copied.");
    field.focus();
    field.setSelectionRange(0, text.length);
    say("This browser did not allow copying. The draft is selected, copy it by hand.");
  };
  el("reply-discard").onclick = () => {
    confirm(true);
    el("reply-discard-no").focus({ preventScroll: true });
  };
  el("reply-discard-no").onclick = () => {
    confirm(false);
    el("reply-discard").focus({ preventScroll: true });
  };
  el("reply-discard-yes").onclick = () => {
    drafts.delete(shown);
    ctx.changed();
    render();
    close();
  };

  return {
    render, close, toggle,
    usable: m => !!m.id && (!!read(m).text || !!current()?.sources.some(s => s.id === m.id)),
    // Message id to its number in the draft of this room.
    picked: () => new Map(current()?.sources.map((s, i) => [s.id, i + 1])),
    // A deleted room takes its draft with it, and says so when there was text.
    forget(ids) {
      let lost = false;
      for (const [id, d] of drafts) if (!ids.has(id)) lost = drafts.delete(id) && !!d.text || lost;
      return lost;
    },
  };
}
