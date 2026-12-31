// Terminal output is untrusted. Use the same URL checks as the room client,
// including for hyperlinks with a display label (OSC 8).
import { anchor, linkProblem, node } from "./dom.js?v=100";
import { trimLink } from "./turns.js?v=100";

function* urls(text) {
  for (const match of text.matchAll(/https?:\/\/[^\s<>"`]+/gi)) {
    if (match.index && /[\w.@:/\\]/.test(text[match.index - 1])) continue;
    const url = trimLink(match[0]);
    if (!linkProblem(url)) yield { url, start: match.index };
  }
}

export function listLinks(box, text) {
  const links = new Set();
  for (const { url } of urls(text)) links.add(url);
  box.hidden = !links.size;
  if (links.size) box.replaceChildren(node("strong", "Links on screen"), ...[...links].map(anchor));
}

// xterm uses one-based buffer coordinates. A URL may span soft wraps, and
// UTF-16 offsets need not match columns (wide cells, combining marks).
function linksAt(term, y) {
  const buffer = term.buffer.active, cols = term.cols;
  let first = y - 1, last = first;
  const reach = Math.ceil(2048 / cols) + 1;
  while (first > 0 && y - first <= reach && buffer.getLine(first)?.isWrapped) first--;
  while (last - y < reach && buffer.getLine(last + 1)?.isWrapped) last++;
  const positions = [], cell = buffer.getNullCell();
  let text = "";
  for (let row = first; row <= last; row++) {
    const line = buffer.getLine(row);
    if (!line) break;
    for (let col = 0; col < cols; col++) {
      if (!line.getCell(col, cell)?.getWidth()) continue;
      const chars = cell.getChars() || " ";
      text += chars;
      for (let i = 0; i < chars.length; i++) positions.push(row * cols + col);
    }
  }
  const point = index => ({ x: index % cols + 1, y: Math.floor(index / cols) + 1 });
  const links = [];
  for (const { url, start } of urls(text)) {
    const range = { start: point(positions[start]), end: point(positions[start + url.length - 1]) };
    if (range.start.y <= y && y <= range.end.y) links.push({ text: url, range });
  }
  return links;
}

export function attachTerminalMouse(term, live) {
  const screen = term.element.querySelector(".xterm-screen");
  let hovered, pressed, gesture;
  function activate(event, url) {
    // xterm can activate on mouseup, even at the end of a drag.
    if (event.type !== "click") return;
    if (event.button !== 0 || event.altKey || event.shiftKey || !live() || linkProblem(url)) return;
    window.open(url, "_blank", "noopener,noreferrer");
  }
  function hover(event, text, range) {
    hovered = { text, range };
    screen.title = text;
  }
  function leave() {
    hovered = null;
    screen.removeAttribute("title");
  }
  term.options.linkHandler = { activate, hover, leave };
  term.registerLinkProvider({
    provideLinks(y, done) {
      done(linksAt(term, y).map(link => ({
        ...link, activate, leave, hover: event => hover(event, link.text, link.range),
      })));
    },
  });

  // The normal xterm linkifier relies on a mouse move before the click. Hit
  // test taps as well, and consume the press before Zellij can receive it.
  function hit(event) {
    const rect = screen.getBoundingClientRect();
    const x = Math.floor((event.clientX - rect.left) * term.cols / rect.width) + 1;
    const row = Math.floor((event.clientY - rect.top) * term.rows / rect.height) + 1;
    if (!(x >= 1 && x <= term.cols && row >= 1 && row <= term.rows)) return;
    const y = row + term.buffer.active.viewportY;
    const contains = ({ range: { start, end } }) =>
      (y > start.y || (y === start.y && x >= start.x)) && (y < end.y || (y === end.y && x <= end.x));
    if (hovered && contains(hovered)) return hovered.text;
    return linksAt(term, y).find(contains)?.text;
  }
  function consume(e) {
    e.preventDefault();
    e.stopImmediatePropagation();
  }
  function cancel() {
    gesture?.abort();
    gesture = pressed = null;
    term.clearSelection();
  }

  // In all-motion mode a hover counts as input and clears xterm's selection.
  // Keep the highlight if the pointer moves between releasing and copying.
  screen.addEventListener("mousemove", event => {
    if (!event.buttons && term.hasSelection() && term.modes.mouseTrackingMode === "any") event.stopPropagation();
  });

  // With mouse reporting, xterm sends the press immediately. Hold it until
  // we know whether this is an app click, a link click or a local drag.
  screen.addEventListener("mousedown", down => {
    if (gesture) cancel();
    pressed = null;
    if (down.button !== 0 || down.altKey || down.shiftKey || !live()) return;
    const url = hit(down);
    if (!url && (down.ctrlKey || down.metaKey || term.modes.mouseTrackingMode === "none")) return;
    consume(down);
    gesture = new AbortController();
    const { signal } = gesture;
    const moved = e => Math.hypot(e.clientX - down.clientX, e.clientY - down.clientY) > 3;
    let dragging = false;
    window.addEventListener("blur", cancel, { signal });
    window.addEventListener("pointercancel", cancel, { signal });
    window.addEventListener("mousemove", event => {
      if (!(event.buttons & 1) || !live()) return cancel();
      if (dragging || !moved(event)) return;
      dragging = true;
      // Start xterm's own selection at the original cell, before this move
      // reaches its document listeners. xterm handles scrolling and wide cells.
      const force = term.modes.mouseTrackingMode !== "none";
      const mac = navigator.platform.startsWith("Mac");
      term.element.dispatchEvent(new MouseEvent("mousedown", {
        clientX: down.clientX, clientY: down.clientY, buttons: 1, detail: 1,
        altKey: force && mac, shiftKey: force && !mac, cancelable: true,
      }));
    }, { capture: true, signal });
    window.addEventListener("mouseup", event => {
      if (event.button !== 0) return;
      gesture.abort();
      gesture = null;
      if (dragging || moved(event) || !screen.contains(event.target) || !live()) return;
      // Clearing on press redraws the rows and can remove the click target.
      if (term.hasSelection()) term.clearSelection();
      if (url) {
        pressed = url;
        consume(event);
      } else if (term.modes.mouseTrackingMode !== "none") {
        // Give xterm the press before the real release reaches document.
        term.element.dispatchEvent(new MouseEvent("mousedown", down));
      }
    }, { capture: true, signal });
  }, true);
  screen.addEventListener("click", event => {
    const down = pressed;
    pressed = null;
    if (!down && event.pointerType !== "touch") return;
    const url = hit(event);
    if (!url || (down && url !== down)) return;
    consume(event);
    activate(event, url);
  }, true);
  return cancel;
}
