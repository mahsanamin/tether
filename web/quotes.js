// The unsent quote of each room, kept in this tab like a draft. Only Reply
// starts one. It shows what will be sent and never changes the draft or who
// gets the message.
import { button, el, node } from "./dom.js?v=104";
import { authorOf, quoted, quoteText } from "./turns.js?v=104";

// ctx: room(), open(target) for the source, focus() for the message box,
// changed() after any change here.
export function createQuotes(ctx) {
  const box = el("reply-quote"), quotes = new Map(), offers = new Map();
  let key;
  const current = () => quotes.get(ctx.room()?.id) || null;
  function set(q) {
    quotes.set(q.room, q);
    offers.delete(q.room);
    ctx.changed();
    ctx.focus();
  }
  // A quote already waiting is never replaced without asking.
  function start(m) {
    const r = ctx.room(), q = quoted(r.id, m, authorOf(m)), now = quotes.get(r.id);
    if (!now || now.message === q.message) return set(q);
    offers.set(r.id, q);
    ctx.changed();
    el("quote-keep").focus();
  }
  function cancel() {
    quotes.delete(ctx.room().id);
    offers.delete(ctx.room().id);
    ctx.changed();
    ctx.focus();
  }
  function act(id, label, run) {
    const b = button(label, run);
    b.id = id;
    return b;
  }
  // solo: there is no agent here, so the quote can only go into a note.
  function render(to, solo) {
    const r = ctx.room(), q = current(), offer = offers.get(r?.id), here = !!q && r.messages.some(m => m.id === q.message);
    const next = JSON.stringify([q, offer, here]);
    box.hidden = !q;
    if (next !== key) {
      key = next;
      box.replaceChildren();
      if (q) {
        const head = node("div", null, "quote-line"), title = node("span", "Replying to ");
        title.append(node("strong", q.author));
        const source = act("quote-source", "See message", () => ctx.open({ room: q.room, message: q.message }));
        source.disabled = !here;
        const drop = act("quote-cancel", "Cancel", cancel);
        drop.setAttribute("aria-label", "Cancel the quote and keep your draft");
        head.append(title, source, drop);
        const sent = node("details"), pre = node("pre", quoteText(q));
        sent.append(node("summary", "What is added below your message"), pre);
        box.append(head, node("div", q.text, "quote-text"));
        if (!here) box.append(node("p", "This message is no longer in the room. Your copy is still sent with the reply."));
        const line = node("p"), who = node("span");
        who.id = "quote-to";
        line.append("Sent as untrusted text. ", who);
        box.append(line, sent);
        if (offer) {
          const ask = node("div", null, "quote-line ask"), text = node("span", "Quote ");
          ask.setAttribute("role", "status");
          text.append(node("strong", offer.author), " instead? “" + offer.text.replace(/\s+/g, " ").slice(0, 60) + "”");
          ask.append(text, act("quote-replace", "Replace", () => set(offer)), act("quote-keep", "Keep current", () => {
            offers.delete(r.id);
            ctx.changed();
            ctx.focus();
          }));
          box.append(ask);
        }
      }
    }
    const who = q && el("quote-to"), names = to.map(a => "@" + a.name).join(", ");
    const text = solo ? "Goes into your note. No agent gets it now."
      : !to.length ? "Choose who gets this message."
      : to.some(a => a.sessionMember) ? "Posted in this room for " + names + "." : "Goes only to " + names + ".";
    if (who && who.textContent !== text) who.textContent = text;
  }
  return {
    start, current, render,
    // The text to send: the person's own words, then the quote they see.
    add: text => current() ? text + "\n\n" + quoteText(current()) : text,
    // Sent. A quote chosen since then stays.
    sent(q) { if (q && quotes.get(q.room) === q) quotes.delete(q.room); },
    forget(ids) { for (const map of [quotes, offers]) for (const id of map.keys()) if (!ids.has(id)) map.delete(id); },
  };
}
