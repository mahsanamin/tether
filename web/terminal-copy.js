// What the Copy / Links panel lists, read from this terminal's own rows.
// Everything stays in this page's memory. Nothing is sent, fetched or stored.
import { anchor, button, linkProblem, node } from "./dom.js?v=102";
import { urls } from "./terminal-links.js?v=102";

const MAX_LINES = 200, MAX_LINKS = 50, MAX_TABS = 16, MAX_JOIN = 20;
const BORDER = /[│┃]/;
const URL_PART = /^[A-Za-z0-9\-._~:/?#[\]@!$&'()*+,;=%]+/;

// One entry per terminal row: its text by column, and whether the terminal
// itself marked it as the continuation of the row above.
function bufferRows(term) {
  const buffer = term.buffer.active, rows = [], cell = buffer.getNullCell();
  for (let y = 0; y < buffer.length; y++) {
    const line = buffer.getLine(y);
    if (!line) break;
    const cells = [];
    for (let x = 0; x < term.cols; x++) {
      const found = line.getCell(x, cell);
      cells.push(!found ? " " : found.getWidth() ? found.getChars() || " " : "");
    }
    rows.push({ cells, wrapped: line.isWrapped });
  }
  return rows;
}

function joinWraps(rows) {
  const lines = [];
  for (const row of rows) {
    const text = row.cells.join("");
    if (row.wrapped && lines.length) lines[lines.length - 1] += text;
    else lines.push(text);
  }
  return lines.map(line => line.trimEnd());
}

// The columns between pane borders. Two rows belong to the same pane only
// when a part of each starts and ends in exactly the same columns.
function parts(cells) {
  const found = [];
  let start = 0;
  for (let x = 0; x <= cells.length; x++) {
    if (x < cells.length && !BORDER.test(cells[x])) continue;
    if (x > start) found.push({ start, end: x, text: cells.slice(start, x).join("") });
    start = x + 1;
  }
  return found;
}

// Zellij paints a long address as separate rows that carry no wrap mark. When
// one runs to the right edge of its pane, offer what may be the whole address.
// It stays a guess: it is only ever offered for copying.
function guesses(rows) {
  const found = new Map(); // address as shown -> possible whole address
  for (let y = 0; y < rows.length - 1; y++) {
    if (rows[y + 1].wrapped) continue;
    for (const part of parts(rows[y].cells)) {
      const last = [...urls(part.text)].at(-1);
      if (!last || last.start + last.url.length !== part.text.length) continue;
      let joined = last.url;
      for (let next = y + 1; next < rows.length && next <= y + MAX_JOIN; next++) {
        const below = parts(rows[next].cells).find(p => p.start === part.start && p.end === part.end);
        const piece = below?.text.match(URL_PART)?.[0];
        if (!piece || /^https?:\/\//i.test(piece)) break;
        joined += piece;
        if (piece.length !== below.text.length) break;
      }
      const [whole] = urls(joined);
      if (whole && whole.url !== last.url && !linkProblem(whole.url)) found.set(last.url, whole.url);
    }
  }
  return found;
}

// past holds rows that a full screen program has painted over. frozen is the
// history being reviewed: then the live screen behind it is not read at all.
export function readTerminal(term, past = [], frozen = null) {
  const alternate = term.buffer.active.type === "alternate";
  const textRows = texts => texts.map(text => {
    const cells = Array.from(text);
    while (cells.length < term.cols) cells.push(" ");
    return { cells, wrapped: false };
  });
  const earlier = frozen ? textRows(frozen) : alternate ? textRows(past) : [];
  const shown = frozen ? [] : bufferRows(term);
  const lines = joinWraps(earlier).concat(joinWraps(shown));
  const maybe = new Map([...guesses(earlier), ...guesses(shown)]);
  const links = new Map(); // newest first
  for (let i = lines.length - 1; i >= 0 && links.size < MAX_LINKS; i--) {
    for (const { url } of [...urls(lines[i])].reverse()) {
      if (links.size < MAX_LINKS && !links.has(url)) links.set(url, { url, guess: maybe.get(url) });
    }
  }
  // Indentation is part of copied code. Only the outer pane borders go.
  const text = lines.map(line => line.replace(/\s*[│┃]?\s*$/, "").replace(/^[│┃]/, ""))
    .filter(line => /[^\s─━│┃┌┐└┘├┤┬┴┼╭╮╯╰]/.test(line)).reverse().slice(0, MAX_LINES);
  return {
    links: [...links.values()], lines: text,
    coverage: frozen ? "Paused history" : earlier.length ? "Current screen and recent history"
      : !alternate && term.buffer.active.baseY ? "Current screen and scrollback" : "Current screen",
  };
}

// Addresses seen in tabs whose identity the connector verified. Bounded, held
// only while this page is open, and never shared between two tabs.
export function createLinkMemory() {
  const tabs = new Map();
  return (key, links) => {
    const merged = new Map();
    for (const link of [...links, ...tabs.get(key) || []]) {
      if (merged.size < MAX_LINKS && !merged.has(link.url)) merged.set(link.url, link);
    }
    const all = [...merged.values()];
    tabs.delete(key);
    if (all.length) tabs.set(key, all);
    if (tabs.size > MAX_TABS) tabs.delete(tabs.keys().next().value);
    return all;
  };
}

function copyRow(value, text, label, copy) {
  const row = node("div", "", "copy-row");
  const act = button("Copy", () => copy(text, value, act));
  act.className = "term-btn";
  act.setAttribute("aria-label", label + " " + text);
  row.append(value, act);
  return row;
}

export function drawLinks(box, links, copy) {
  if (!links.length) return box.replaceChildren(node("p", "No web links found here.", "copy-empty"));
  box.replaceChildren(...links.flatMap(({ url, guess }) => {
    // The address itself opens it. Copy is the separate button beside it.
    const open = anchor(url);
    open.className = "copy-value";
    const item = node("div", "", "copy-item");
    item.append(copyRow(open, url, "Copy link", copy));
    if (guess) {
      item.append(node("small", "Possible wrapped link. Check before using."),
        copyRow(node("bdi", guess, "copy-value"), guess, "Copy guessed link", copy));
    }
    return item;
  }));
}

export function drawLines(box, lines, copy) {
  if (!lines.length) return box.replaceChildren(node("p", "No text here yet.", "copy-empty"));
  box.replaceChildren(...lines.map(line => {
    const act = button(null, () => copy(line, value, act)), value = node("bdi", line, "copy-value");
    act.className = "copy-line";
    act.append(value);
    return act;
  }));
}
