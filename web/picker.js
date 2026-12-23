// Finding a session: multi-word search, starred sessions, and the command that
// attaches one from a terminal on its own computer.

// Every word must appear somewhere, in any order and in any part.
export function matches(query, parts) {
  const text = parts.map(p => p.toLowerCase());
  return query.toLowerCase().split(/\s+/).filter(Boolean).every(word => text.some(p => p.includes(word)));
}

// To run on the computer that has the session. The name is one literal shell
// word after --, so it is never read as an option or a subcommand. A name that
// cannot be typed safely gets no command.
export function attachCommand(session) {
  if (!session || /[\p{C}\p{Zl}\p{Zp}]/u.test(session)) return "";
  return "zellij attach -- '" + session.replaceAll("'", "'\\''") + "'";
}

// Starred sessions, as exact computer and name pairs, kept in this browser.
export function createStars(changed) {
  const KEY = "tether-starred", MAX = 200;
  let pairs = [];
  function read() {
    try {
      const saved = JSON.parse(localStorage.getItem(KEY));
      pairs = (Array.isArray(saved) ? saved : []).filter(p => typeof p?.[0] === "string" && typeof p[1] === "string").slice(0, MAX);
    } catch { pairs = []; }
  }
  read();
  addEventListener("storage", e => {
    if (e.key !== KEY && e.key !== null) return;
    read();
    changed();
  });
  const has = (machine, session) => pairs.some(p => p[0] === machine && p[1] === session);
  return {
    has,
    list: () => pairs.map(([machine, session]) => ({ machine, session })),
    toggle(machine, session) {
      pairs = has(machine, session) ? pairs.filter(p => p[0] !== machine || p[1] !== session)
        : [...pairs, [machine, session]].slice(-MAX);
      try { localStorage.setItem(KEY, JSON.stringify(pairs)); } catch {}
      changed();
    },
  };
}
