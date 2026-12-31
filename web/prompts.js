import { itemKey, itemLink } from "./links.js?v=101";

// A socket report only covers commits using Tether's editor. An empty
// prompt list alone tells us nothing about the connector's opt-in.
export function promptCoverage(machines, connected) {
  if (!connected) return "Git editor reporting is unknown while disconnected.";
  if (!machines.length) return "No computers connected to report Git editor prompts.";
  const on = [], off = [], checking = [], missing = [];
  for (const m of machines) {
    if (m.error) missing.push(m.name);
    else if (m.reported === false) checking.push(m.name);
    else if (m.monitored === true) on.push(m.name);
    else if (m.monitored === false) off.push(m.name);
    else missing.push(m.name);
  }
  const count = machines.length + (machines.length === 1 ? " computer" : " computers");
  return [
    "Git editor reporting on " + on.length + " of " + count + (on.length ? " (" + on.join(", ") + ")" : "") + ".",
    off.length && "Off on " + off.join(", ") + ".",
    checking.length && "Checking " + checking.join(", ") + ".",
    missing.length && "No status from " + missing.join(", ") + ".",
  ].filter(Boolean).join(" ");
}

// Keep the same input node while unrelated session snapshots arrive.
export function createPrompts(list, send, openLive) {
  const panel = list.querySelector(".questions");
  const title = document.createElement("strong");
  title.setAttribute("aria-live", "polite");
  panel.append(title);
  const cards = new Map();

  function card(machine, prompt) {
    const { session, pane, question, choices, generation, kind } = prompt;
    const box = document.createElement("article");
    box.className = "question";
    const label = document.createElement("strong");
    label.textContent = session + " · " + machine + " · Pane " + pane;
    const id = itemKey("prompt", machine, session, pane, generation);
    box.dataset.prompt = id;
    label.append(itemLink({ view: "input", prompt: id }, "Git prompt on " + machine + " in " + session + ", pane " + pane));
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
      if (!send("term_answer", { machine, session, pane, generation, answer })) return;
      lock();
      return true;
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
        if (input.value.trim() && submit(input.value)) input.value = "";
      });
      post.disabled = true;
      input.addEventListener("input", () => {
        post.disabled = pending || !input.value.trim() || /[\p{C}\p{Z}]/u.test(input.value.replaceAll(" ", ""));
      });
    }
    for (const choice of choices) button(choice, () => submit(choice));
    const live = button("Open live", () => {
      if (box.isConnected) openLive(machine, session, pane);
    });
    live.classList.add("open-live");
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
    panel.hidden = !keys.size;
    title.textContent = "Git editor prompts (" + keys.size + ")";
  };
}
