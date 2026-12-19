// Keep the same input node while unrelated session snapshots arrive.
export function createPrompts(list, send, openLive) {
  const panel = document.createElement("li");
  panel.style.cssText = "padding:8px;overflow-wrap:anywhere;flex:none";
  const title = document.createElement("strong");
  title.setAttribute("aria-live", "polite");
  const coverage = document.createElement("div");
  coverage.className = "term-none";
  panel.append(title, coverage);
  list.prepend(panel);
  const cards = new Map();

  function card(machine, prompt) {
    const { session, pane, question, choices, generation, kind } = prompt;
    const box = document.createElement("article");
    box.style.cssText = "margin-top:10px;padding:12px;border:1px solid var(--border);border-radius:12px;background:var(--surface);display:grid;gap:10px;min-width:0;grid-template-columns:minmax(0,1fr)";
    const label = document.createElement("strong");
    label.textContent = session + " · " + machine + " · Pane " + pane;
    const message = document.createElement("div");
    message.textContent = question;
    const actions = document.createElement("div");
    actions.style.cssText = "display:flex;flex-wrap:wrap;gap:6px";
    box.append(label, message, actions);
    function button(text, click) {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = text;
      b.className = "term-btn";
      b.style.cssText = "min-height:44px;max-width:100%;white-space:normal;overflow-wrap:anywhere";
      b.addEventListener("click", click);
      actions.append(b);
      return b;
    }
    let pending = false;
    function lock() {
      if (pending) return;
      pending = true;
      for (const el of actions.children) el.disabled = true;
      const status = document.createElement("div");
      status.textContent = "Waiting for confirmation";
      box.append(status);
    }
    function submit(answer) {
      if (pending || !box.isConnected) return;
      lock();
      send("term_answer", { machine, session, pane, generation, answer });
    }
    if (kind === "subject") {
      const input = document.createElement("input");
      input.type = "text";
      input.autocomplete = "off";
      input.maxLength = 200;
      input.placeholder = "Public subject only";
      input.setAttribute("aria-label", question);
      input.style.cssText = "width:100%;min-width:0;font-size:16px;padding:10px;border:1px solid var(--border);border-radius:8px;background:var(--bg);color:var(--text)";
      actions.append(input);
      const post = button("Send to " + machine, () => {
        if (input.value.trim()) submit(input.value);
        input.value = "";
      });
      post.disabled = true;
      input.addEventListener("input", () => {
        post.disabled = pending || !input.value.trim() || /[\p{C}\p{Z}]/u.test(input.value.replaceAll(" ", ""));
      });
    }
    for (const choice of choices) button(choice, () => submit(choice));
    const live = button("Open live", () => openLive(machine, session, pane));
    box.append(live);
    return { box, lock };
  }

  return function update(machines) {
    const keys = new Set();
    for (const m of machines) {
      for (const p of m.prompts || []) {
        const key = JSON.stringify([m.name, p.session, p.pane, p.generation]);
        keys.add(key);
        if (!cards.has(key)) {
          const entry = card(m.name, p);
          cards.set(key, entry);
          panel.append(entry.box);
        }
        if (p.sending) cards.get(key).lock();
      }
    }
    for (const [key, entry] of cards) {
      if (!keys.has(key)) {
        entry.box.remove();
        cards.delete(key);
      }
    }
    panel.hidden = !machines.length;
    title.textContent = "Needs input (" + keys.size + ")";
    const off = machines.filter(m => !m.monitored).map(m => m.name);
    coverage.textContent = "Only opted-in Git editors report prompts. Other tools are unmonitored." +
      (off.length ? " Monitoring off on " + off.join(", ") + "." : "");
  };
}
