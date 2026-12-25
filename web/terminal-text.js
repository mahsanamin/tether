// The terminal owns the text. Nothing here reads from, or writes to, chat.
import { el } from "./dom.js?v=62";
import { copyText } from "./links.js?v=62";
import { attachLinks, listLinks } from "./terminal-links.js?v=62";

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

export function createTerminalText({ current, typing, sendInput, desktop }) {
  const more = el("term-more"), copy = el("term-copy"), paste = el("term-paste");
  const dialog = el("term-clipboard"), box = el("clipboard-text"), note = el("clipboard-note");
  const confirm = el("clipboard-confirm"), cancel = el("clipboard-cancel"), links = el("clipboard-links");
  let term, job;

  function canPaste() {
    return !!current()?.stream && !current().progress && typing() && !document.hidden;
  }
  function valid(item) {
    return item && item === job && dialog.open && item.owner === current()
      && item.stream === current()?.stream && (!item.paste || canPaste());
  }
  function clear() {
    job = null;
    box.value = note.textContent = "";
    links.replaceChildren();
    confirm.disabled = true;
  }
  function close(sent = false) {
    clear();
    dialog.close();
    if (sent && desktop.matches && canPaste()) term.focus();
    else more.querySelector("summary").focus({ preventScroll: true });
  }
  cancel.onclick = () => close();
  dialog.oncancel = event => { event.preventDefault(); close(); };
  dialog.onclose = () => { if (!dialog.open) clear(); };

  function update() {
    if (!current()) term = null;
    copy.disabled = !current()?.stream;
    paste.hidden = !!current()?.progress;
    paste.disabled = !canPaste();
    paste.title = paste.disabled ? "Enable typing to paste text" : "Review text before sending";
    if (job && !valid(job)) {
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
      note.textContent = "Use Share a photo for images. Only plain text can be pasted here.";
    }
  };
  function show(pasting, text) {
    const owner = current();
    if (dialog.open || !owner?.stream || document.hidden || (pasting && !canPaste())) return;
    const item = job = { owner, stream: owner.stream, paste: pasting };
    more.open = false;
    el("clipboard-target").textContent = owner.session + " on " + owner.machine;
    el("clipboard-title").textContent = pasting ? "Review pasted text" : "Copy terminal text";
    box.readOnly = !pasting;
    box.setAttribute("aria-label", pasting ? "Text to send" : "Terminal text to copy");
    box.placeholder = pasting ? "Paste or type text here" : "No text on screen";
    cancel.textContent = pasting ? "Cancel" : "Close";
    confirm.textContent = pasting ? "Send text" : "Copy text";
    links.hidden = true;
    if (pasting) {
      preview(text || "");
    } else {
      const screen = visibleText(term);
      box.value = text || term.getSelection() || screen;
      listLinks(links, screen);
      confirm.disabled = !box.value;
      note.textContent = "Select part of the text or copy it all. In the terminal, hold Option on Mac or Shift elsewhere while dragging to select.";
    }
    dialog.showModal();
    return item;
  }
  copy.onclick = () => show(false);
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
    const done = await copyText(start === end ? box.value : box.value.slice(start, end));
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
    attachLinks(terminal, () => current() === owner && !!owner.stream && !document.hidden);
    terminal.attachCustomKeyEventHandler(event => {
      if (event.altKey || !(event.metaKey || event.ctrlKey)) return true;
      const key = event.key.toLowerCase();
      // Leave paste to the browser's paste event, including the photo handler.
      if (key === "v") return false;
      if (key !== "c" || (!terminal.hasSelection() && !event.metaKey && !event.shiftKey)) return true;
      event.preventDefault();
      if (event.type === "keydown" && !event.repeat && current() === owner) {
        const selection = terminal.getSelection();
        if (!selection) show(false);
        else copyText(selection).then(done => {
          if (!done && current() === owner) show(false, selection);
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
  return { attach, update };
}
