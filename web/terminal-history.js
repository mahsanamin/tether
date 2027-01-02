// Keep only rendered text from this attachment. Zellij paints over rows in
// place, often in the alternate buffer where xterm has no scrollback.
import { el } from "./dom.js?v=104";

const LIMIT = 2000;
const lineText = line => line?.translateToString(true).trimEnd().slice(0, 2048) ?? "";

// Compare the moving part of a pane. A border can be repainted at column
// one as a row reaches the top, even when the text did not change.
function displaced(before, after) {
  let start = 0, end = before.length, stop = after.length;
  while (start < end && before[start] === after[start]) start++;
  while (end > start && stop > start && before[end - 1] === after[stop - 1]) {
    end--;
    stop--;
  }
  if (start === end) return [];
  const content = row => row.replace(/^[│┃]|[│┃]$/g, "").trim();
  // Look for the longest suffix that survived at the top of the new frame.
  for (let i = Math.max(start + 1, end - (stop - start)); i < end; i++) {
    let j = i, text = false;
    while (j < end && content(before[j]) === content(after[start + j - i])) {
      if (content(before[j])) text = true;
      j++;
    }
    if (j === end && text) return before.slice(start, i);
  }
  // Appending to a prompt or filling empty rows is not a scroll.
  if (end === start + 1 && after[start]?.startsWith(before[start])) return [];
  const lost = before.slice(start, end);
  return lost.some(Boolean) ? lost : [];
}

function outputHistory(term) {
  let past = [], screen = [], outgoing = [], top, redraw = false;
  let base = 0, offset = 0, count = 0;
  function reset() {
    past = [];
    screen = [];
    outgoing = [];
    count = 0;
    top = undefined;
    redraw = false;
    base = offset = 0;
  }
  // A single write can scroll many lines. The scroll event comes just
  // after xterm drops the top row, so remember it before the first feed.
  const feed = term.onLineFeed(() => {
    const b = term.buffer.active;
    if (b.type === "alternate" && (top === undefined || b.cursorY === 1)) top = lineText(b.getLine(0));
  });
  const scroll = term.onScroll(() => {
    const b = term.buffer.active;
    if (b.type === "alternate") {
      if (top !== undefined) outgoing[count++ % LIMIT] = top;
      top = lineText(b.getLine(0));
    } else if (b.baseY > base || (b.baseY === LIMIT && b.viewportY === offset)) {
      outgoing[count++ % LIMIT] = lineText(b.getLine(b.baseY - 1));
    }
    base = b.baseY;
    offset = b.viewportY;
  });
  // Scoped panes can send the complete viewport, including rows taller
  // than the phone, followed by another clear and the same viewport.
  const erase = term.parser.registerCsiHandler({ final: "J" }, ([mode]) => {
    if (mode === 2) {
      outgoing = [];
      count = 0;
      top = undefined;
      redraw = true;
    }
    return false; // xterm still performs the erase
  });
  function capture(resized = false) {
    const b = term.buffer.active;
    base = b.baseY;
    offset = b.viewportY;
    const rows = Array.from({ length: term.rows }, (_, i) => lineText(b.getLine(base + i)));
    top = rows[0];
    while (rows.length && !rows.at(-1)) rows.pop();
    if (count > LIMIT) outgoing = outgoing.slice(count % LIMIT).concat(outgoing.slice(0, count % LIMIT));
    const next = redraw ? outgoing.concat(rows).slice(-LIMIT) : rows;
    if (!resized) {
      const lost = !redraw && outgoing.length ? outgoing : displaced(screen, next);
      if (lost.length) past = past.concat(lost).slice(-LIMIT);
    }
    screen = next;
    outgoing = [];
    count = 0;
    redraw = false;
  }
  const resize = term.onResize(() => capture(true));
  return {
    capture, reset,
    past: () => past,
    rows: () => past.concat(screen).slice(-LIMIT),
    blankRows: () => past.length ? Math.max(0, term.rows - screen.length) : 0,
    dispose() {
      for (const listener of [feed, scroll, erase, resize]) listener.dispose();
      reset();
    },
  };
}

export function attachTerminalHistory(term, { active, remote, reading }) {
  const grid = term.element.querySelector(".xterm-screen");
  const panel = el("term-history"), text = el("term-history-text"), live = el("term-history-live");
  const history = outputHistory(term), events = new AbortController();
  const { signal } = events;
  let swipe, momentum, rowHeight;
  const atScale = () => Math.abs((window.visualViewport?.scale ?? 1) - 1) <= 0.01;
  const selected = () => term.hasSelection() || !window.getSelection().isCollapsed;
  const allowed = () => active() && atScale() && !selected();
  const zellij = () => remote() && ["vt200", "drag", "any"].includes(term.modes.mouseTrackingMode);
  function cancel() {
    swipe = null;
    cancelAnimationFrame(momentum);
  }
  function back() {
    cancel();
    if (panel.hidden) return;
    panel.hidden = true;
    text.textContent = "";
    term.element.inert = false;
    if (active()) term.scrollToBottom();
    reading(false);
  }
  function show() {
    const rows = history.rows();
    if (!rows.length) return false;
    rowHeight = grid.getBoundingClientRect().height / term.rows;
    text.style.font = term.options.fontSize + "px/" + rowHeight + "px " + term.options.fontFamily;
    // Preserve the space below a short prompt so the screen stays under
    // the finger and even a small amount of displaced text is reachable.
    text.style.paddingBottom = history.blankRows() * rowHeight + "px";
    text.textContent = rows.join("\n");
    panel.hidden = false;
    text.scrollTop = text.scrollHeight;
    if (!text.scrollTop) {
      panel.hidden = true;
      text.textContent = "";
      return false;
    }
    reading(true);
    term.element.inert = true;
    return true;
  }

  // Capture before xterm's touch handler. In particular, it must not pan
  // the underlying buffer during pinch, selection or a local drag.
  term.element.addEventListener("touchstart", event => {
    cancel();
    if (!panel.hidden || event.touches.length !== 1 || !allowed()) return;
    const { identifier, clientX, clientY } = event.touches[0];
    const bounds = grid.getBoundingClientRect();
    if (clientX < bounds.left || clientX >= bounds.right || clientY < bounds.top || clientY >= bounds.bottom) return;
    swipe = { identifier, clientX, clientY, last: clientY, time: event.timeStamp, remote: zellij(),
      step: Math.max(12, 2 * bounds.height / term.rows) };
  }, { capture: true, passive: true, signal });
  term.element.addEventListener("touchmove", event => {
    event.stopImmediatePropagation();
    if (!swipe || !allowed() || event.touches.length !== 1 || swipe.remote !== zellij()) return cancel();
    const touch = event.touches[0];
    if (touch.identifier !== swipe.identifier) return cancel();
    if (!swipe.vertical) {
      const dx = Math.abs(touch.clientX - swipe.clientX), dy = Math.abs(touch.clientY - swipe.clientY);
      if (Math.max(dx, dy) < 6) return;
      if (dx >= dy) return cancel();
      swipe.vertical = true;
    }
    if (event.cancelable) event.preventDefault();
    const delta = swipe.last - touch.clientY;
    if (swipe.remote) {
      // Keep Zellij's negotiated mouse protocol and the original pane.
      const steps = Math.trunc(delta / swipe.step);
      swipe.last -= steps * swipe.step;
      const { clientX, clientY } = swipe;
      for (let i = 0; i < Math.min(Math.abs(steps), 6) && allowed() && zellij(); i++) {
        grid.dispatchEvent(new WheelEvent("wheel", {
          clientX, clientY, bubbles: true, cancelable: true, deltaMode: 1, deltaY: Math.sign(steps),
        }));
      }
    } else {
      if (panel.hidden && (delta >= 0 || !show())) return;
      text.scrollTop += delta;
      swipe.speed = delta / Math.max(8, event.timeStamp - swipe.time);
      swipe.time = event.timeStamp;
      swipe.last = touch.clientY;
    }
  }, { capture: true, passive: false, signal });
  term.element.addEventListener("touchcancel", cancel, { signal });
  term.element.addEventListener("touchend", event => {
    const drag = swipe;
    cancel();
    if (!drag?.speed || panel.hidden || event.timeStamp - drag.time > 100
      || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    // Only the first drag starts on xterm. Subsequent gestures scroll the
    // text natively, including momentum and selection handles.
    let last = performance.now(), speed = Math.max(-3, Math.min(3, drag.speed));
    function coast(now) {
      if (!allowed() || panel.hidden) return;
      const dt = Math.min(32, now - last);
      last = now;
      text.scrollTop += speed * dt;
      speed *= Math.exp(-dt / 220);
      if (Math.abs(speed) > .04 && text.scrollTop > 0) momentum = requestAnimationFrame(coast);
    }
    momentum = requestAnimationFrame(coast);
  }, { signal });
  text.addEventListener("touchstart", cancel, { passive: true, signal });
  text.addEventListener("scroll", () => {
    if (!panel.hidden && !swipe && !selected() && text.scrollTop + text.clientHeight >= text.scrollHeight - 1) back();
  }, { signal });
  live.addEventListener("click", back, { signal });
  const buffer = term.buffer.onBufferChange(() => {
    back();
    history.reset();
  });
  return {
    capture: history.capture, past: history.past, back,
    // The paused text being reviewed, and any part of it that is highlighted.
    frozen: () => panel.hidden ? null : text.textContent.split("\n"),
    selection() {
      const range = window.getSelection();
      return !panel.hidden && !range.isCollapsed && text.contains(range.anchorNode) && text.contains(range.focusNode)
        ? range.toString() : "";
    },
    snapshot() {
      if (panel.hidden) return null;
      const selection = window.getSelection();
      if (!selection.isCollapsed && text.contains(selection.anchorNode) && text.contains(selection.focusNode)) return selection.toString();
      const first = Math.floor(text.scrollTop / rowHeight);
      const end = Math.ceil((text.scrollTop + text.clientHeight) / rowHeight);
      return text.textContent.split("\n").slice(first, end).join("\n");
    },
    dispose() {
      events.abort();
      buffer.dispose();
      history.dispose();
      back();
    },
  };
}
