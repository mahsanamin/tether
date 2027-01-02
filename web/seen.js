// What changed in a room's plan and statements since Work last showed them
// here. It compares values in the memory of this page, room by room. Nothing is
// stored or sent, so a reload starts fresh and other browsers never notice.
import { same } from "./dom.js?v=103";
import { statementsOf } from "./statements.js?v=103";

// plan(room): the owner's fields by name, or null when the server sends none.
export function createSeen(plan) {
  const rooms = new Map();
  // Text by member id, "" for no statement and null for one that is unreadable.
  function words(r) {
    const { state, of } = statementsOf(r);
    return state === "known" ? new Map([...of].map(([id, s]) => [id, s.state === "set" ? s.text : s.state === "none" ? "" : null])) : null;
  }
  // Take over the current values. What cannot be read now keeps its old one.
  function adopt(old, now) {
    if (now.plan) old.plan = now.plan;
    if (now.words) old.words = new Map([...old.words || [], ...[...now.words].filter(([, text]) => text !== null)]);
  }
  return {
    // A new snapshot. Only a first look or this page's own save counts as seen.
    follow(list) {
      for (const id of rooms.keys()) if (!list.some(r => r.id === id)) rooms.delete(id);
      for (const r of list) {
        const now = { plan: plan(r), words: words(r) }, old = rooms.get(r.id) || {};
        rooms.set(r.id, old);
        old.plan ||= now.plan;
        if (old.own && now.plan && r.revision > old.own.revision) {
          for (const [key, value] of Object.entries(old.own.values)) if (same(value, now.plan[key])) {
            old.plan[key] = value;
            if (old.view?.plan) old.view.plan[key] = value;
          }
          delete old.own;
        }
        if (!old.words) old.words = now.words;
        else if (now.words) {
          for (const id of old.words.keys()) if (!now.words.has(id)) old.words.delete(id);
          for (const [id, text] of now.words) {
            // A session that joined later starts without a statement.
            if (!old.words.has(id)) old.words.set(id, text === null ? null : "");
            else if (old.words.get(id) === null) old.words.set(id, text);
          }
        }
      }
    },
    changes(r) {
      const old = rooms.get(r.id), now = plan(r), said = words(r);
      return { fields: old?.plan && now ? Object.keys(now).filter(key => !same(now[key], old.plan[key])) : [],
        members: new Set(old?.words && said ? [...said].filter(([id, text]) => text !== null && old.words.has(id) && old.words.get(id) !== null && old.words.get(id) !== text).map(([id]) => id) : []) };
    },
    // The overview shows this room now. It counts once the person leaves.
    look(r) {
      const old = rooms.get(r.id);
      if (old) old.view = { plan: plan(r), words: words(r) };
    },
    leave(id) {
      const old = rooms.get(id);
      if (old?.view) adopt(old, old.view);
      if (old) delete old.view;
    },
    // This page sent these values. They are its own when they come back.
    sent(id, revision, values) {
      const old = rooms.get(id);
      if (old) old.own = { revision, values };
    },
    refused(id) { delete rooms.get(id)?.own; },
    // One field was compared by hand, in a conflict.
    settle(r, key) {
      const old = rooms.get(r.id), now = plan(r);
      if (old?.plan && now && key in now) old.plan[key] = now[key];
    },
  };
}
