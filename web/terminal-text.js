// The terminal owns the text. Nothing here reads from, or writes to, chat.
import { el } from "./dom.js?v=103";
import { copyText } from "./links.js?v=103";
import { createLinkMemory, drawLines, drawLinks, readTerminal } from "./terminal-copy.js?v=103";
import { attachTerminalMouse } from "./terminal-links.js?v=103";

function visibleText(term) {
  const buffer = term.buffer.active;
  let text = "";
  for (let y = buffer.viewportY; y < buffer.viewportY + term.rows; y++) {
    const line = buffer.getLine(y);
    if (!line) break;
    if (y > buffer.viewportY && !line.isWrapped) text += "\n";
    text += line.translateToString(!buffer.getLine(y + 1)?.isWrapped);
  }
  return text.trimEnd();
}

// Show exactly what Send text will type. Never include Return, Tab, escape or
// other terminal keys, even if the clipboard contains a whole command block.
const plain = text => text.replace(/\r\n|[\r\n\t\u2028\u2029]/g, " ").replace(/\p{Cc}/gu, "");

export function createTerminalText({ current, typing, sendInput, desktop, history, verifiedTab }) {
  const more = el("term-more"), copy = el("term-copy"), paste = el("term-paste");
  const dialog = el("term-clipboard"), box = el("clipboard-text"), note = el("clipboard-note");
  const confirm = el("clipboard-confirm"), cancel = el("clipboard-cancel"), links = el("clipboard-links");
  const lines = el("clipboard-lines"), views = el("clipboard-views"), scope = el("clipboard-scope");
  const remember = createLinkMemory();
  let term, job, cancelMouse, opener;

  function canPaste() {
    return !!current()?.stream && !current().progress && typing() && !document.hidden;
  }
  function valid(item) {
    return item && item === job && dialog.open && item.owner === current()
      && item.stream === current()?.stream && (!item.paste || canPaste());
  }
  function clear() {
    job = null;
    box.value = note.textContent = scope.textContent = "";
    links.replaceChildren();
    lines.replaceChildren();
    confirm.disabled = true;
  }
  function close(sent = false) {
    clear();
    dialog.close();
    if (sent && desktop.matches && canPaste()) term.focus();
    else (opener || copy).focus({ preventScroll: true });
  }
  cancel.onclick = () => close();
  dialog.oncancel = event => { event.preventDefault(); close(); };
  dialog.onclose = () => { if (!dialog.open) clear(); };

  function update() {
    if (!current()?.stream || document.hidden) cancelMouse?.();
    if (!current()) term = cancelMouse = null;
    copy.disabled = !current()?.stream;
    paste.hidden = !!current()?.progress;
    paste.disabled = !canPaste();
    paste.title = paste.disabled ? "Turn typing on to paste text" : "Review text before sending";
    if (job && (document.hidden || !valid(job))) {
      clear();
      dialog.close();
    }
  }

  function preview(text) {
    const clean = plain(text);
    if (box.value !== clean) box.value = clean;
    const long = box.value.length > 16384;
    confirm.disabled = long || !box.value;
    note.textContent = long ? "Shorten the text to 16,384 characters or fewer."
      : "Line breaks and tabs become spaces. Other control characters are removed. Press Enter separately in the terminal.";
  }
  box.oninput = () => {
    if (!job?.paste) return;
    job.edited = true;
    preview(box.value);
  };
  box.onpaste = event => {
    if (event.clipboardData?.files.length) {
      event.preventDefault();
      note.textContent = "Use the file sharing button for attachments. Only plain text can be pasted here.";
    }
  };
  // Only what this attachment has drawn, so a switch never lists old output.
  function read() {
    const owner = current();
    if (!term || !owner?.stream || !owner.received) return null;
    const view = history(), frozen = view?.frozen() ?? null;
    const found = readTerminal(term, view?.past(), frozen), tab = verifiedTab();
    if (tab && !frozen) found.links = remember(tab.key, found.links);
    return { ...found, tab };
  }

  function view(name) {
    for (const choice of views.children) choice.setAttribute("aria-pressed", String(choice.dataset.view === name));
    links.hidden = name !== "links";
    lines.hidden = name !== "lines";
    box.hidden = confirm.hidden = name !== "text";
    note.textContent = name === "text"
      ? "Select part of the text or copy it all. You can also drag directly in the terminal and press Cmd+C or Ctrl+Shift+C."
      : name === "lines" ? "Newest first. Tap a line to copy it." : "";
  }
  for (const choice of views.children) choice.onclick = () => view(choice.dataset.view);

  async function copyItem(item, text, value, act) {
    if (!valid(item)) return;
    const done = await copyText(text, () => valid(item), dialog);
    if (!valid(item)) return;
    note.textContent = done ? "Copied." : "The browser blocked copying. Use your device’s Copy command on the selected text.";
    for (const row of lines.querySelectorAll("[data-copied]")) delete row.dataset.copied;
    if (!done) window.getSelection().selectAllChildren(value);
    else if (act.classList.contains("copy-line")) act.dataset.copied = "";
    else act.textContent = "Copied";
  }

  function show(pasting, text) {
    const owner = current();
    if (dialog.open || !owner?.stream || document.hidden || (pasting && !canPaste())) return;
    const item = job = { owner, stream: owner.stream, paste: pasting };
    opener = pasting || text ? more.querySelector("summary") : copy;
    more.open = false;
    el("clipboard-target").textContent = owner.session + " on " + owner.machine;
    el("clipboard-title").textContent = pasting ? "Review pasted text" : text ? "Copy terminal text" : "Copy / Links";
    box.readOnly = !pasting;
    box.setAttribute("aria-label", pasting ? "Text to send" : "Terminal text to copy");
    box.placeholder = pasting ? "Paste or type text here" : "No text on screen";
    cancel.textContent = pasting ? "Cancel" : "Close";
    confirm.textContent = pasting ? "Send text" : "Copy text";
    links.hidden = lines.hidden = views.hidden = scope.hidden = true;
    box.hidden = confirm.hidden = false;
    if (pasting) {
      preview(text || "");
    } else if (text) {
      box.value = text;
      confirm.disabled = false;
      note.textContent = "Use your device’s Copy command on the selected text.";
    } else {
      const reviewing = history()?.snapshot() ?? null;
      const chosen = term.getSelection() || history()?.selection() || "";
      const found = read();
      box.value = found ? chosen || (reviewing ?? visibleText(term)) : "";
      confirm.disabled = !box.value;
      const copyOne = (...args) => copyItem(item, ...args);
      drawLinks(links, found?.links || [], copyOne);
      drawLines(lines, found?.lines || [], copyOne);
      scope.textContent = !found ? "No output from this terminal yet."
        : found.tab ? "Tab: " + found.tab.name + " · " + found.coverage + ". Links include ones seen here earlier."
        : "This session · " + found.coverage + ". Not split by tab.";
      views.hidden = scope.hidden = false;
      view(found && chosen ? "text" : found?.links.length ? "links" : "lines");
    }
    dialog.showModal();
    if (!pasting && !box.hidden) {
      box.focus();
      box.select();
    }
    return item;
  }
  copy.onclick = () => show(false);
  // Pressing the button must not drop the highlight it is about to copy.
  copy.addEventListener("mousedown", event => event.preventDefault());
  paste.onclick = async () => {
    const item = show(true);
    if (!item) return;
    // On private HTTP pages there may be no clipboard API. Leave the editor
    // usable, and never overwrite a manual paste with a late clipboard read.
    let text;
    try { text = await navigator.clipboard.readText(); } catch {}
    if (!valid(item) || item.edited) return;
    if (text) preview(text);
    else {
      note.textContent = "Paste text into the box to review it before sending.";
      box.focus();
    }
  };
  confirm.onclick = async () => {
    const item = job;
    if (!valid(item) || confirm.disabled) return;
    if (item.paste) {
      if (box.value !== plain(box.value) || !box.value || box.value.length > 16384) return preview(box.value);
      if (sendInput(box.value)) close(true);
      else note.textContent = "Could not send. Check the connection and typing.";
      return;
    }
    const start = box.selectionStart, end = box.selectionEnd;
    const done = await copyText(start === end ? box.value : box.value.slice(start, end), () => valid(item));
    if (!valid(item)) return;
    note.textContent = done ? "Copied." : "Use your device’s Copy command on the selected text.";
    if (!done) {
      box.focus();
      if (start === end) box.select();
      else box.setSelectionRange(start, end);
    }
  };

  function attach(terminal, owner) {
    term = terminal;
    const live = () => current() === owner && !!owner.stream && !document.hidden;
    cancelMouse = attachTerminalMouse(terminal, live);
    function pageSelection() {
      const range = window.getSelection();
      return range && !range.isCollapsed && !terminal.element.contains(range.anchorNode);
    }
    // Keep xterm's native copy listener out of a browser selection.
    terminal.element.addEventListener("copy", event => {
      if (!live() || pageSelection()) event.stopImmediatePropagation();
    }, true);
    terminal.attachCustomKeyEventHandler(event => {
      if (event.altKey || !(event.metaKey || event.ctrlKey)) return true;
      const key = event.key.toLowerCase();
      // Leave paste to the browser's paste event, including the photo handler.
      if (key === "v") return false;
      if (key !== "c") return true;
      if (!live() || pageSelection()) return false;
      if (!terminal.hasSelection() && !event.metaKey && !event.shiftKey) return true;
      event.preventDefault();
      if (event.type === "keydown" && !event.repeat && terminal.hasSelection()) {
        const selection = terminal.getSelection();
        const stillSelected = () => live() && !dialog.open && !pageSelection() && terminal.getSelection() === selection;
        if (selection) copyText(selection, stillSelected).then(done => {
          if (!done && stillSelected()) show(false, selection);
        });
      }
      return false;
    });
    // The photo handler on the parent sees file and mixed pastes first.
    terminal.element.addEventListener("paste", event => {
      event.preventDefault();
      event.stopPropagation();
      if (current() !== owner || !canPaste()) return;
      const text = event.clipboardData?.getData("text/plain");
      if (text) show(true, text);
    }, true);
  }
  // Called while a verified tab is still attached, just before it is left.
  return { attach, update, keep: () => { if (verifiedTab()) read(); } };
}
