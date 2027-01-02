// A batch belongs to one reviewed stream. The relay still receives one file
// at a time and only an explicit Insert can send terminal input.
import { button as makeButton, el, node, options } from "./dom.js?v=103";
import { limitText, nameProblem, sizeText } from "./files.js?v=103";
import { requestId } from "./management.js?v=103";

const CHUNK = 192 * 1024, MAX = 25 * 1024 * 1024, COUNT = 6;
const TYPES = ["image/png", "image/jpeg", "image/webp", "image/gif"];
const PHOTOS_ONLY = "Photos only. Update the connector and any SSH bridge to share documents.";
const imageName = name => /\.(?:png|jpg|jpeg|webp|gif|avif|bmp|heic|heif|tif|tiff|apng|jxl)$/i.test(name);
const suffix = name => /.+\.([a-z0-9]{1,16})$/i.exec(name.normalize("NFKC").replace(/[. ]+$/, "").replace(/^[. ]+/, ""))?.[1].toLowerCase() || "bin";
const token = value => typeof value === "string" && /^[0-9a-f]{32}$/.test(value);
const matches = (t, s) => t && s && t.machine === s.machine && t.session === s.session;
const safePath = path => /^\/[A-Za-z0-9._/-]+$/.test(path) && !/[\r\n]/.test(path);

function validResult(p, extension = p.extension) {
  if (!Number.isSafeInteger(p.expires) || p.expires < 0 || p.expires > 8640000000000 || (p.expires && p.expires * 1000 <= Date.now())) return false;
  const path = p.path;
  if (typeof path !== "string" || path.length > 1024 || /[^A-Za-z0-9._ /-]/.test(path) || !path.startsWith("/")) return false;
  if (path.split("/").slice(1).some(dir => ["", ".", ".."].includes(dir))) return false;
  const match = /\/\.tether-photos\/[a-f0-9]{32}\.(\d+)\.(jpg|png|file\.[a-z0-9]{1,16})$/.exec(path);
  return match && match[1] === String(p.expires)
    && (extension ? match[2] === "file." + extension : ["jpg", "png"].includes(match[2]));
}

function encode(bytes) {
  let binary = "";
  for (let i = 0; i < bytes.length; i += 8192) binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
  return btoa(binary);
}

// Browsers can preview just the first frame of an animation. Check the
// container before decoding, even for a file with an empty MIME type.
// The relay still validates the complete original and does all processing.
function stillGif(bytes) {
  const table = flags => flags & 128 ? 6 << (flags & 7) : 0;
  let at = 13 + table(bytes[10]), frames = 0;
  while (at < bytes.length) {
    const tag = bytes[at++];
    if (tag === 0x3b) return frames === 1;
    if (tag === 0x21) at++; // Extension label
    else if (tag === 0x2c) {
      if (++frames > 1) return false;
      at += 9 + table(bytes[at + 8]) + 1; // Descriptor, palette and LZW size
    } else return false;
    while (bytes[at]) at += bytes[at] + 1;
    at++;
  }
  return false;
}

async function stillImage(file) {
  const head = new Uint8Array(await file.slice(0, 32).arrayBuffer());
  const tag = at => String.fromCharCode(...head.subarray(at, at + 4));
  if (head[0] === 0xff && head[1] === 0xd8 && head[2] === 0xff) return true;
  if (tag(0) === "RIFF" && tag(8) === "WEBP") {
    return tag(12) === "VP8 " || tag(12) === "VP8L" || (tag(12) === "VP8X" && !(head[20] & 2));
  }
  if (tag(0) === "GIF8") return stillGif(new Uint8Array(await file.arrayBuffer()));
  if (tag(0) !== "\x89PNG" || tag(4) !== "\r\n\x1a\n") return null;
  const png = new DataView(await file.arrayBuffer());
  for (let at = 8; at + 12 <= png.byteLength; at += 12 + png.getUint32(at)) {
    const type = png.getUint32(at + 4);
    if (type === 0x6163544c) return false; // acTL precedes the first IDAT
    if (type === 0x49444154) return true;
  }
  return false;
}

export function createPhotos(ctx) {
  const dialog = el("photo-dialog"), top = el("photo-open"), button = el("term-photo"), terminal = el("term-open");
  const input = el("photo-input"), drop = el("photo-drop"), paste = el("photo-paste"), list = el("photo-list");
  const select = el("photo-target"), connect = el("photo-connect"), share = el("photo-share"), progress = el("photo-progress");
  const path = el("photo-path"), copy = el("photo-copy"), insert = el("photo-insert"), status = el("photo-status");
  const another = el("photo-another"), retry = el("photo-retry"), resume = el("photo-continue"), errors = el("photo-errors");
  const items = [];
  const withState = state => items.filter(item => item.state === state);
  let picked = "", bound = null, batch = null, pending = null;
  let clock, trigger, choices = "", revision = 0, reading = false, preparing = false, serial = 0;

  function fitPaths() {
    if (!dialog.open) return;
    for (const field of dialog.querySelectorAll("textarea")) {
      if (!field.clientWidth) continue;
      field.style.height = "auto";
      field.style.height = field.scrollHeight + 2 + "px";
    }
  }
  window.addEventListener("resize", fitPaths);

  // A computer reconnecting under the same name is a different choice.
  function targets() {
    return ctx.machines().flatMap(m => {
      if (!ctx.online() || m.photos !== true || !token(m.photo_epoch) || m.error || !m.reported
        || !Number.isSafeInteger(m.photo_bytes) || m.photo_bytes <= 0 || !Array.isArray(m.sessions)) return [];
      return m.sessions.flatMap(s => {
        if (s.exited !== false || ctx.progress(m.name, s.name) || ctx.changing(m.name, s.name)
          || m.sessions.filter(row => row.name.toLowerCase() === s.name.toLowerCase()).length !== 1) return [];
        return [{
          key: JSON.stringify([m.name, s.name, m.photo_epoch, s.manage_id, m.terminal_files === true]),
          label: s.name + " on " + m.name + (m.transport === "ssh" ? " · SSH" : ""),
          machine: m.name, session: s.name, epoch: m.photo_epoch, days: m.photo_days, limit: Math.min(MAX, m.photo_bytes),
          files: m.terminal_files === true,
        }];
      });
    });
  }
  function acceptsFiles() {
    return targets().some(t => (!picked || t.key === picked) && t.files);
  }
  function live(list) {
    const current = ctx.current();
    if (document.hidden || !current?.stream || current.progress || current.photoEpoch !== ctx.epoch(current.machine)) return null;
    return list.find(t => matches(t, current));
  }
  function sameStream() {
    return batch && batch.key === picked && batch.stream === ctx.current()?.stream
      && live(targets())?.key === batch.key;
  }
  function tell(text = "", error = false) {
    status.toggleAttribute("data-error", error);
    status.textContent = text;
  }
  function invalidateReads() {
    revision++;
    reading = false;
    input.value = "";
  }
  function discard(item) {
    items.splice(items.indexOf(item), 1);
    item.file = null;
    item.thumb.width = 0;
    item.row.remove();
  }
  function reset() {
    invalidateReads();
    clearTimeout(clock);
    clearTimeout(pending?.timer);
    pending = batch = null;
    for (const item of [...items]) discard(item);
    serial = 0;
    path.value = errors.textContent = "";
    el("photo-result").hidden = true;
    tell();
  }
  function lost() {
    const interrupted = !!pending;
    reset();
    picked = "";
    bound = null;
    tell(interrupted ? "Sharing stopped. Check the computer for files already saved."
      : "The session changed. Choose the session and files again.", true);
  }
  function expire() {
    clearTimeout(clock);
    let next = Infinity;
    for (const item of withState("saved")) {
      if (!validResult(item)) {
        item.state = "expired";
        item.detail.textContent = "Expired";
        item.path = path.value = "";
        el("photo-result").hidden = true;
        item.field?.remove();
        item.copy?.remove();
        item.field = item.copy = null;
        tell("A file expired. Its path is no longer available.", true);
      } else if (item.expires) next = Math.min(next, item.expires * 1000);
    }
    if (isFinite(next)) clock = setTimeout(update, Math.min(2147483647, Math.max(0, next - Date.now() + 10)));
  }

  function drawDraft(target, attached) {
    const limit = target?.limit || MAX, n = items.length;
    const files = acceptsFiles(), plural = files ? "files" : "photos";
    const opening = picked && matches(target, ctx.current()) && ctx.opening();
    const full = n === COUNT;
    select.disabled = select.options.length < 2;
    drop.disabled = full;
    paste.hidden = !navigator.clipboard?.read;
    paste.disabled = reading || full;
    paste.textContent = reading ? "Reading clipboard…" : "Paste from clipboard";
    if (files) input.removeAttribute("accept");
    else input.accept = TYPES.join(",");
    el("photo-title").textContent = "Share " + plural;
    el("photo-choose").textContent = full ? "Selection full" : (n ? "Add " : "Choose ") + plural;
    el("photo-formats").textContent = (n ? "" : files ? "Paste or drop PDFs, other files or still images. "
      : "Paste or drop still PNG, JPEG, WebP or GIF images. ") + "Up to " + limitText(limit) + " each.";
    connect.hidden = !picked || attached;
    connect.disabled = !!opening;
    connect.textContent = opening ? "Opening…" : "Open session";
    share.hidden = !!picked && !attached;
    share.disabled = !attached || !n || reading || items.some(i => i.state !== "ready" || i.file.size > limit || (i.extension && !files));
    const what = items.some(i => i.extension) || (!n && files) ? "file" : "photo";
    share.textContent = "Share " + what + (n === 1 ? "" : n ? "s (" + n + ")" : "s");
    const help = el("photo-help");
    if (!ctx.online()) help.textContent = "Offline. Choose a session when Tether reconnects.";
    else if (select.disabled) help.textContent = "No sessions can receive files. Connect a computer with an updated connector and a running terminal.";
    else if (!picked) help.textContent = "Choose a session. Nothing is sent until you share.";
    else if (!attached) help.textContent = "Open " + target.label + " view only to review the " + plural + ".";
    else {
      const retention = target.days === 0 ? "No automatic expiry." : "Expires in " + target.days + (target.days === 1 ? " day." : " days.");
      help.textContent = "Saves privately on " + target.machine + ". " + retention + " Nothing is typed or sent to an agent.";
    }
    if (!files && !select.disabled) help.textContent += " " + PHOTOS_ONLY;
  }

  function drawBatch(saved) {
    const n = items.length, single = n === 1 && saved.length === 1;
    const failed = withState("failed").length, unsent = withState("unsent").length;
    select.disabled = share.disabled = true;
    share.hidden = !pending;
    connect.hidden = true;
    share.textContent = "Sharing…";
    retry.hidden = !!pending || !failed;
    retry.textContent = "Retry failed (" + failed + ")";
    resume.hidden = !!pending || !unsent;
    resume.textContent = "Share remaining (" + unsent + ")";
    el("photo-recovery").hidden = retry.hidden && resume.hidden;
    const destination = batch.session + " on " + batch.machine;
    el("photo-saved").textContent = pending ? destination : single ? "Saved on " + batch.machine + " for " + batch.session
      : saved.length + " of " + n + " saved · " + destination;
    if (single) {
      el("photo-path-label").textContent = "File path";
      el("photo-result").hidden = false;
      path.value = saved[0].path;
    }
    for (const item of saved) {
      if (single || item.field) continue;
      const field = item.field = node("textarea", null, "photo-path");
      field.readOnly = true;
      field.rows = 2;
      field.spellcheck = false;
      field.setAttribute("aria-label", "Path for " + item.name);
      field.value = item.path;
      item.copy = makeButton("Copy", () => copyPaths(item), "term-btn photo-copy");
      item.copy.setAttribute("aria-label", "Copy path for " + item.name);
      item.row.append(item.copy, field);
    }
    fitPaths();
    const help = el("photo-help");
    if (pending) help.textContent = "You can close this panel. Keep the tab visible and the session connected.";
    else if (withState("unconfirmed").length) help.textContent = "Delivery not confirmed. Check ~/.tether-photos on " + batch.machine + " before sharing that file again.";
    else if (saved.length) {
      const how = insert.hidden ? "Copy the saved " + (saved.length === 1 ? "path" : "paths") + " to use in the session."
        : "Insert types only the saved " + (saved.length === 1 ? "path" : "paths") + " without pressing Enter.";
      help.textContent = (single ? saved[0].detail.textContent + " " : "") + how;
    } else help.textContent = failed ? "Retry sends only failed files." : "Choose new files to share.";
  }

  function update() {
    const available = targets(), active = live(available), current = ctx.current();
    top.hidden = !!active && !current.roomTab;
    button.hidden = button.disabled = !active;
    const target = available.find(t => t.key === picked);
    if ((picked && !target) || (bound && (current?.stream !== bound || active?.key !== picked))) lost();
    expire();
    const saved = withState("saved");
    const noun = active?.files ? "files" : "photos";
    button.title = pending ? "Sharing " + noun + "…" : saved.length ? "File paths ready" : "Share " + noun + " with this terminal";
    button.setAttribute("aria-label", button.title);
    const topFiles = active ? active.files : available.some(t => t.files);
    top.querySelector("span").textContent = topFiles ? "Files" : "Photo";
    top.title = topFiles ? "Share files with a terminal" : "Share photos with a terminal";
    top.setAttribute("aria-label", top.title);
    button.toggleAttribute("data-path", !!saved.length);
    button.toggleAttribute("data-sharing", !!pending);
    if (!dialog.open) return;
    const pairs = [["", "Choose a running session"], ...available.map(t => [t.key, t.label])];
    const changed = JSON.stringify(pairs);
    if (choices !== changed) {
      choices = changed;
      options(select, pairs, picked);
    }
    select.value = picked;
    const attached = !!active && active.key === picked;
    if (attached) bound = current.stream;
    const n = items.length;
    dialog.toggleAttribute("data-selected", n > 0);
    el("photo-count").textContent = pending ? "File " + (items.indexOf(pending.item) + 1) + " of " + n
      : batch ? saved.length + " saved" : n + " of " + COUNT;
    el("photo-draft").hidden = el("photo-picker").hidden = !!batch;
    el("photo-saved").hidden = !batch;
    progress.hidden = !pending;
    list.hidden = !n || (n === 1 && !!saved.length);
    for (const item of items) {
      item.row.dataset.state = item.state;
      item.remove.hidden = !!batch;
      if (item.state === "ready") item.detail.textContent = item.dimensions + " · " + sizeText(item.file.size);
    }
    another.hidden = !batch || !!pending;
    another.textContent = batch?.files ? "New files" : n === 1 ? "New photo" : "New photos";
    copy.hidden = !saved.length || !!pending;
    insert.hidden = copy.hidden || !ctx.typing() || !saved.every(item => safePath(item.path));
    copy.textContent = saved.length > 1 ? "Copy paths" : "Copy path";
    insert.textContent = saved.length > 1 ? "Insert paths" : "Insert path";
    if (batch) return drawBatch(saved);
    el("photo-recovery").hidden = true;
    drawDraft(picked ? target : null, attached);
  }

  function show(from) {
    if (dialog.open || document.hidden) return;
    trigger = from;
    update();
    if (!batch) {
      const active = live(targets());
      picked = active?.key || "";
      bound = active ? ctx.current().stream : null;
      tell();
    }
    dialog.showModal();
    update();
    (pending ? el("photo-close") : !copy.hidden ? copy : batch ? another : drop).focus({ preventScroll: true });
  }
  function closed() {
    if (dialog.open || !trigger) return;
    invalidateReads();
    dialog.removeAttribute("data-photo-drop");
    if (!batch) {
      reset();
      picked = "";
      bound = null;
    } else {
      // A closed panel does not cancel a transfer. Keep confirmed paths for
      // reopening after enabling typing, without retaining decoded photos.
      path.value = "";
      el("photo-result").hidden = true;
      for (const item of items) {
        item.thumb.width = 0;
        item.thumb.hidden = true;
      }
      tell();
    }
    if (trigger.isConnected && trigger.getClientRects().length) trigger.focus({ preventScroll: true });
    trigger = null;
  }
  function close() {
    dialog.close();
    closed();
  }
  top.onclick = () => show(top);
  button.onclick = () => show(button);
  el("photo-close").onclick = close;
  dialog.oncancel = event => { event.preventDefault(); close(); };
  dialog.onclose = closed;
  document.addEventListener("visibilitychange", () => {
    if (document.hidden && (dialog.open || batch)) {
      lost();
      update();
    }
  });

  select.onchange = () => {
    if (!dialog.open || picked === select.value) return;
    if (picked) {
      const hadFiles = items.length || reading;
      reset();
      if (hadFiles) tell("The target changed. Choose files for this session.", true);
    } else invalidateReads();
    picked = select.value;
    bound = null;
    const target = targets().find(t => t.key === picked);
    if (target) for (const item of [...items]) {
      if (item.extension && !target.files) {
        reject(item.name, PHOTOS_ONLY);
        discard(item);
      } else if (item.file.size > target.limit) {
        reject(item.name, "Over the session limit of " + limitText(target.limit));
        discard(item);
      }
    }
    update();
  };
  connect.onclick = () => {
    const target = targets().find(t => t.key === picked);
    if (!dialog.open || document.hidden || !target || batch || connect.disabled) return;
    tell();
    ctx.open(target);
    update();
  };
  another.onclick = () => {
    if (pending || !dialog.open) return;
    reset();
    update();
    drop.focus();
  };

  // Keep at most one full image decoded. The rows hold only small canvases.
  // A removed row can never come back, even if its decoder finishes late.
  async function prepare() {
    if (preparing) return;
    preparing = true;
    while (true) {
      const item = items.find(i => i.state === "checking");
      if (!item) break;
      let bitmap;
      try {
        const still = await stillImage(item.file);
        if (!item.file) continue;
        if (still === null && !item.file.type.startsWith("image/") && !imageName(item.name)) {
          if (!acceptsFiles()) {
            discard(item);
            reject(item.name, PHOTOS_ONLY);
          } else {
            item.extension = suffix(item.name);
            const label = item.extension === "bin" || item.extension.length > 5 ? "FILE" : item.extension.toUpperCase();
            item.thumb.replaceWith(node("span", label, "file-kind"));
            item.dimensions = "File";
            item.state = "ready";
          }
          update();
          continue;
        }
        if (!still) throw Error();
        bitmap = await createImageBitmap(item.file);
        if (!item.file) continue;
        const w = bitmap.width, h = bitmap.height;
        if (!w || !h || w * h > 40000000 || Math.max(w, h) > 32768) throw Error();
        const scale = Math.min(1, 192 / Math.max(w, h));
        const canvas = item.thumb;
        canvas.width = Math.max(1, Math.round(w * scale));
        canvas.height = Math.max(1, Math.round(h * scale));
        canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
        item.dimensions = w + " × " + h;
        item.state = "ready";
      } catch {
        if (!item.file) continue;
        discard(item);
        reject(item.name, "Choose a valid still PNG, JPEG, WebP or GIF up to 40 megapixels");
      } finally {
        bitmap?.close();
      }
      update();
    }
    preparing = false;
  }
  function add(file, name) {
    const row = node("li", null, "photo-item"), thumb = node("canvas", null, "photo-thumbnail");
    thumb.setAttribute("aria-hidden", "true");
    const info = node("div"), label = node("bdi", name, "photo-name");
    label.title = name;
    const detail = node("span", "Checking file…", "photo-detail");
    info.append(label, detail);
    const remove = makeButton("×", () => {
      if (batch || !items.includes(item)) return;
      const at = items.indexOf(item);
      discard(item);
      update();
      (items[at]?.remove || items.at(-1)?.remove || drop).focus();
    }, "icon-btn photo-remove");
    remove.setAttribute("aria-label", "Remove " + name);
    const item = { row, thumb, file, name, remove, detail, state: "checking" };
    row.append(thumb, info, remove);
    items.push(item);
    list.append(row);
  }
  function reject(name, message) {
    const line = name + " · " + message + (message.endsWith(".") ? "" : ".");
    errors.textContent += (errors.textContent ? "\n" : "") + line;
  }
  function checkFile(file, limit) {
    const name = file?.name?.replace(/[\p{Cc}\p{Cf}]/gu, "").trim()
      || (file?.type === "application/pdf" ? "Document " + (++serial) + ".pdf" : "Photo " + (++serial));
    const problem = nameProblem(file?.name || name);
    if (!file) reject(name, "Could not read this clipboard file");
    else if (problem) reject(name, problem);
    else if (!file.size) reject(name, "Choose a nonempty file");
    else if (file.type.startsWith("image/") && !TYPES.includes(file.type)) reject(name, "Choose a still PNG, JPEG, WebP or GIF");
    else if (file.size > limit) reject(name, "Over the file limit of " + limitText(limit));
    else add(file, name);
  }
  function finishSelection(extra) {
    const noun = acceptsFiles() ? "file" : "photo";
    if (extra) reject(extra + " " + noun + (extra === 1 ? "" : "s") + " skipped", "Up to " + COUNT + " per batch");
    update();
    prepare();
  }
  function choose(files) {
    if (!dialog.open || document.hidden || !files.length) return;
    if (batch) {
      if (pending || withState("saved").length !== items.length) {
        return tell(pending ? "Wait for sharing to finish before adding files." : "Start a new batch to add files.", true);
      }
      reset();
    }
    tell();
    errors.textContent = "";
    const limit = targets().find(t => t.key === picked)?.limit || MAX;
    let extra = 0;
    for (const file of files) {
      if (items.length >= COUNT) extra++;
      else checkFile(file, limit);
    }
    finishSelection(extra);
  }
  drop.onclick = () => input.click();
  input.onchange = () => {
    const files = [...input.files];
    input.value = "";
    choose(files);
  };
  paste.onclick = async () => {
    if (batch || reading || !dialog.open) return;
    const id = revision, limit = targets().find(t => t.key === picked)?.limit || MAX;
    const current = () => id === revision && dialog.open && !document.hidden;
    let found = false, extra = 0;
    reading = true;
    tell();
    errors.textContent = "";
    update();
    try {
      for (const item of await navigator.clipboard.read()) {
        if (!current()) return;
        // A clipboard item can offer several encodings of the same image.
        const type = acceptsFiles() && item.types.includes("application/pdf") ? "application/pdf"
          : item.types.find(type => TYPES.includes(type));
        if (!type && !item.types.some(t => t.startsWith("image/"))) continue;
        found = true;
        // Do not materialize clipboard blobs beyond the remaining slots.
        if (items.length >= COUNT) { extra++; continue; }
        let file;
        try { if (type) file = await item.getType(type); }
        catch {}
        if (!current()) return;
        if (items.length >= COUNT) extra++;
        else {
          checkFile(file, limit);
          update();
          prepare();
        }
      }
    } catch {}
    if (!current()) return;
    reading = false;
    if (!found) tell("Could not read a file. Paste it here or choose a file.", true);
    finishSelection(extra);
  };

  // Capture before xterm, including file pastes that also carry text or HTML.
  // Leave text-only paste and the Room and Chat composers alone.
  for (const surface of [terminal, dialog, top]) {
    const indicator = surface === terminal ? terminal : dialog;
    const carries = data => data?.files?.length || [...data?.types || []].includes("Files")
      || [...data?.items || []].some(item => item.kind === "file" || item.type?.startsWith("image/"));
    function accept(e) {
      if (surface === terminal && (!ctx.current()?.stream || terminal.hidden || !terminal.getClientRects().length)) return;
      const data = e.clipboardData || e.dataTransfer;
      if (!carries(data)) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      indicator.removeAttribute("data-photo-drop");
      if (surface === terminal && button.disabled) return;
      const files = [...data.files || []];
      if (!files.length) for (const item of data.items || []) {
        if (item.kind === "file") files.push(item.getAsFile());
      }
      show(surface === terminal ? button : top);
      if (files.length) choose(files);
      else tell("Choose a file or paste one from the clipboard.", true);
    }
    surface.addEventListener("paste", accept, true);
    surface.addEventListener("drop", accept, true);
    surface.addEventListener("dragover", e => {
      if (!carries(e.dataTransfer)) return;
      e.preventDefault();
      e.stopPropagation();
      const allowed = !pending && (surface !== terminal || !button.disabled);
      e.dataTransfer.dropEffect = allowed ? "copy" : "none";
      indicator.toggleAttribute("data-photo-drop", allowed);
    }, true);
    surface.addEventListener("dragleave", e => {
      if (!surface.contains(e.relatedTarget)) indicator.removeAttribute("data-photo-drop");
    });
  }

  // Only this run's queued rows may start. A retry never includes a saved
  // photo or an attempt whose outcome is unknown.
  function start(state) {
    if (!dialog.open || pending || reading) return;
    const target = live(targets());
    if (!target || target.key !== picked || bound !== ctx.current().stream) return update();
    const run = withState(state);
    if (!run.length || run.some(i => i.file.size > target.limit || (i.extension && !target.files))) return update();
    if (state === "ready") {
      if (batch || run.length !== items.length) return;
      batch = { ...target, stream: bound };
    } else if (!sameStream()) return update();
    invalidateReads();
    errors.textContent = path.value = "";
    el("photo-result").hidden = true;
    for (const item of run) {
      item.state = "queued";
      item.detail.textContent = "Waiting";
    }
    advance();
  }
  share.onclick = () => start("ready");
  retry.onclick = () => start("failed");
  resume.onclick = () => start("unsent");

  function advance() {
    if (!sameStream()) return update();
    const item = items.find(i => i.state === "queued");
    if (!item) {
      tell();
      update();
      if (dialog.open) (!copy.hidden ? copy : !retry.hidden ? retry : !resume.hidden ? resume : another).focus({ preventScroll: true });
      return;
    }
    item.state = "sending";
    item.detail.textContent = "Sharing…";
    const job = pending = { item, request: requestId(), size: item.file.size, offset: 0 };
    job.timer = setTimeout(() => unconfirmed(job), 95000);
    progress.max = job.size;
    progress.value = 0;
    tell();
    update();
    next(job);
  }
  function finish(job, state, message, pause = false) {
    if (pending !== job) return;
    clearTimeout(job.timer);
    pending = null;
    const item = job.item;
    item.state = state;
    item.detail.textContent = message;
    if (state !== "failed") item.file = null;
    if (pause) for (const rest of withState("queued")) {
      rest.state = "unsent";
      rest.detail.textContent = "Not sent";
    }
    advance();
  }
  function unconfirmed(job) {
    finish(job, "unconfirmed", "Not confirmed. The file may already be saved.", true);
  }
  async function next(job) {
    if (job !== pending || job.reading) return;
    if (!sameStream()) return update();
    const { request, size, offset } = job;
    job.reading = true;
    let data;
    try {
      data = encode(new Uint8Array(await job.item.file.slice(offset, offset + CHUNK).arrayBuffer()));
    } catch {
      return finish(job, "failed", "Could not read this file.", true);
    }
    if (job !== pending) return;
    if (!sameStream()) return update();
    job.reading = false;
    job.offset = Math.min(offset + CHUNK, size);
    progress.value = job.offset;
    job.item.detail.textContent = job.offset === size ? "Waiting for confirmation…" : "Sharing · " + Math.floor(job.offset * 100 / size) + "%";
    const { machine, session, stream } = batch;
    const file = job.item.extension ? {filename:job.item.name, mime:job.item.file.type} : {};
    if (!ctx.send("term_photo", { request, machine, session, stream, size, offset, data, ...file })) unconfirmed(job);
  }
  function frame(type, p) {
    const job = pending;
    if (!job || job.request !== p.request) return;
    if (!sameStream()) return update();
    if (type === "term_photo_failed") {
      if (p.code === "stale") {
        lost();
        return update();
      }
      if (!["busy", "limit", "invalid", "invalid_file", "photos_only", "failed"].includes(p.code)) return unconfirmed(job);
      return finish(job, "failed", p.message || "Could not save this file.", p.code === "busy" || p.code === "photos_only");
    }
    if (p.stream !== batch.stream) return;
    if (type === "term_photo_next" && p.offset === job.offset && p.offset > 0 && p.offset < job.size) return next(job);
    if (type !== "term_photo_ready" || job.offset !== job.size || !matches(batch, p)) return;
    if (!validResult(p, job.item.extension || "") || items.some(i => i.path === p.path)) return unconfirmed(job);
    job.item.path = p.path;
    job.item.expires = p.expires;
    const expiry = p.expires ? "Expires " + new Date(p.expires * 1000).toLocaleString() + "." : "No automatic expiry.";
    finish(job, "saved", items.length === 1 ? expiry : "Saved · " + expiry);
  }

  // Never use the contents of a text field as terminal input. Check the
  // original confirmations again, including expiry if a timer was delayed.
  function confirmed() {
    if (!dialog.open || !sameStream()) return null;
    const saved = withState("saved");
    return saved.length && saved.every(item => validResult(item)) ? saved : null;
  }
  async function copyPaths(only) {
    const saved = confirmed();
    if (!saved || (only && !saved.includes(only))) return update();
    const selected = only ? [only] : saved;
    const text = selected.map(i => i.path).join(" "), id = revision;
    let copied = false;
    try {
      await navigator.clipboard.writeText(text);
      copied = true;
    } catch {}
    if (id !== revision || !dialog.open || !sameStream() || !selected.every(item => validResult(item))) return;
    if (copied) return tell(selected.length === 1 ? "Path copied." : "Paths copied.");
    const field = selected.length === 1 && selected[0].field || path;
    if (field === path) {
      el("photo-path-label").textContent = selected.length === 1 ? "File path" : "Saved paths";
      el("photo-result").hidden = false;
    }
    field.value = text;
    fitPaths();
    field.focus();
    field.select();
    tell("Selected. Use your device’s copy command.");
  }
  copy.onclick = () => copyPaths();
  insert.onclick = () => {
    const saved = confirmed();
    if (!saved || pending || !ctx.typing() || !saved.every(i => safePath(i.path))) return update();
    if (!ctx.insert(saved.map(i => i.path).join(" "))) return tell("Could not insert. Check the session.", true);
    close();
  };
  return { update, frame };
}
