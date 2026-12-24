// A selected file stays in this tab until Share photo. Only a confirmed path
// on the same stream can be inserted, and only by the separate Insert button.
import { el, options } from "./dom.js?v=51";
import { sizeText } from "./files.js?v=51";
import { requestId } from "./management.js?v=51";

const CHUNK = 192 * 1024, MAX = 25 * 1024 * 1024;
const TYPES = ["image/png", "image/jpeg", "image/webp", "image/gif"];
const token = value => typeof value === "string" && /^[0-9a-f]{32}$/.test(value);
const matches = (t, s) => t && s && t.machine === s.machine && t.session === s.session;
const safePath = path => /^\/[A-Za-z0-9._/-]+$/.test(path) && !/[\r\n]/.test(path);

function validResult(p) {
  if (!Number.isSafeInteger(p.expires) || p.expires < 0 || (p.expires && p.expires * 1000 <= Date.now())) return false;
  const path = p.path;
  if (typeof path !== "string" || path.length > 1024 || /[^A-Za-z0-9._ /-]/.test(path) || !path.startsWith("/")) return false;
  if (path.split("/").slice(1).some(dir => ["", ".", ".."].includes(dir))) return false;
  const match = /\/\.tether-photos\/[a-f0-9]{32}\.(\d+)\.(?:jpg|png)$/.exec(path);
  return match && match[1] === String(p.expires);
}

function encode(bytes) {
  let binary = "";
  for (let i = 0; i < bytes.length; i += 8192) binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
  return btoa(binary);
}

export function createPhotos(ctx) {
  const dialog = el("photo-dialog"), top = el("photo-open"), button = el("term-photo"), terminal = el("term-open");
  const input = el("photo-input"), drop = el("photo-drop"), paste = el("photo-paste"), preview = el("photo-preview");
  const select = el("photo-target"), connect = el("photo-connect"), share = el("photo-share"), progress = el("photo-progress");
  const path = el("photo-path"), copy = el("photo-copy"), insert = el("photo-insert"), status = el("photo-status");
  let picked = "", bound = null, file = null, url = "", ready = false, pending = null, saved = null;
  let clock, trigger, choices = "", revision = 0;

  function fitPath() {
    if (!dialog.open || !saved) return;
    path.style.height = "auto";
    path.style.height = path.scrollHeight + 2 + "px";
  }
  window.addEventListener("resize", fitPath);

  // A computer reconnecting under the same name is a different choice.
  function targets() {
    return ctx.machines().flatMap(m => {
      if (!ctx.online() || m.photos !== true || !token(m.photo_epoch) || m.error || !m.reported
        || !Number.isSafeInteger(m.photo_bytes) || m.photo_bytes <= 0 || !Array.isArray(m.sessions)) return [];
      return m.sessions.flatMap(s => {
        if (s.exited !== false || ctx.progress(m.name, s.name) || ctx.changing(m.name, s.name)
          || m.sessions.filter(row => row.name.toLowerCase() === s.name.toLowerCase()).length !== 1) return [];
        return [{
          key: JSON.stringify([m.name, s.name, m.photo_epoch, s.manage_id]),
          label: s.name + " on " + m.name + (m.transport === "ssh" ? " · SSH" : ""),
          machine: m.name, session: s.name, epoch: m.photo_epoch, days: m.photo_days, limit: Math.min(MAX, m.photo_bytes),
        }];
      });
    });
  }
  function live(list) {
    const current = ctx.current();
    if (!current?.stream || current.progress || current.photoEpoch !== ctx.epoch(current.machine)) return null;
    return list.find(t => matches(t, current));
  }
  function sameStream(item) {
    const current = ctx.current();
    return !!current?.stream && current.stream === item.stream && matches(item, current)
      && live(targets())?.key === item.key;
  }
  function tell(text = "", error = false) {
    status.toggleAttribute("data-error", error);
    status.textContent = text;
  }
  function release() {
    revision++;
    if (url) URL.revokeObjectURL(url);
    url = "";
    file = null;
    ready = false;
    input.value = "";
    preview.removeAttribute("src");
    preview.hidden = true;
    el("photo-choose").textContent = "Choose a photo";
    el("photo-formats").textContent = "Paste or drop a PNG, JPEG, WebP or still GIF";
  }
  function forgetPath() {
    saved = null;
    clearTimeout(clock);
    path.value = "";
    el("photo-saved").textContent = "";
  }
  function stop() {
    if (!pending) return;
    clearTimeout(pending.timer);
    pending = null;
  }
  function update() {
    const list = targets(), active = live(list), current = ctx.current();
    top.hidden = !!active && !current.roomTab;
    button.hidden = !active;
    button.disabled = !active;
    if (pending && !sameStream(pending)) {
      stop();
      if (!dialog.open) release();
    }
    if (saved && (!sameStream(saved) || !validResult(saved))) {
      forgetPath();
      tell("The session changed or the photo expired. Choose a session again.", true);
    }
    button.title = pending ? "Sharing photo…" : saved ? "Photo path ready" : "Share a photo with this terminal";
    button.toggleAttribute("data-path", !!saved);
    button.toggleAttribute("data-sharing", !!pending);
    if (!dialog.open) return;
    const target = list.find(t => t.key === picked);
    if ((picked && !target) || (bound && (current?.stream !== bound || active?.key !== picked))) {
      stop();
      forgetPath();
      picked = "";
      bound = null;
      tell("The session changed. Choose a session again before sharing.", true);
    }
    const items = [["", "Choose a running session"], ...list.map(t => [t.key, t.label])];
    const changed = JSON.stringify(items);
    if (choices !== changed) {
      choices = changed;
      options(select, items, picked);
    }
    select.value = picked;
    select.disabled = !list.length || !!pending;
    const attached = !!active && active.key === picked;
    if (attached) bound = current.stream;
    const opening = picked && matches(target, current) && ctx.opening();
    const result = !!saved;
    el("photo-draft").hidden = el("photo-picker").hidden = result;
    el("photo-result").hidden = el("photo-another").hidden = copy.hidden = !result;
    insert.hidden = !result || !ctx.typing() || !safePath(saved.path);
    share.hidden = result || (!!picked && !attached);
    share.disabled = !attached || !ready || !!pending || file?.size > target?.limit;
    share.textContent = pending ? "Sharing…" : "Share photo";
    connect.hidden = result || !picked || attached;
    connect.disabled = !!opening;
    connect.textContent = opening ? "Opening…" : "Open session";
    drop.disabled = paste.disabled = !!pending;
    paste.hidden = !navigator.clipboard?.read || !!file;
    progress.hidden = !pending;
    const help = el("photo-help");
    if (saved) {
      if (path.value !== saved.path) {
        path.value = saved.path;
        fitPath();
      }
      el("photo-saved").textContent = "Saved on " + saved.machine + " for " + saved.session;
      const until = saved.expires ? "Expires " + new Date(saved.expires * 1000).toLocaleString() + "." : "No automatic expiry.";
      help.textContent = until + (insert.hidden ? " Copy the path to use it in the session." : " Insert path types only the path. It does not press Enter.");
    } else if (!ctx.online()) help.textContent = "Offline. Choose a session when Tether reconnects.";
    else if (!list.length) help.textContent = "No sessions can receive photos. Connect a computer with an updated connector and a running terminal.";
    else if (!picked) help.textContent = "Open a session to share the photo. It stays here until you choose Share photo.";
    else if (!attached) help.textContent = "Open " + target.label + " view only. This keeps the photo here for review.";
    else if (file?.size > target.limit) help.textContent = "Choose a photo up to " + sizeText(target.limit) + ".";
    else {
      const retention = target.days === 0 ? "No automatic expiry." : "Expires in " + target.days + (target.days === 1 ? " day." : " days.");
      help.textContent = "Saves a private copy on " + target.machine + ". " + retention + " Nothing is typed or sent to an agent.";
    }
  }
  function show(from) {
    if (dialog.open) return;
    trigger = from;
    const active = live(targets());
    picked = active?.key || "";
    bound = active ? ctx.current().stream : null;
    if (!pending) tell();
    update();
    dialog.showModal();
    update();
    (pending ? el("photo-close") : saved ? copy : drop).focus({ preventScroll: true });
  }
  top.onclick = () => show(top);
  button.onclick = () => show(button);
  el("photo-close").onclick = () => dialog.close();
  dialog.addEventListener("close", () => {
    if (dialog.open) return;
    // Closing the panel never abandons a transfer already authorized.
    if (!pending) release();
    dialog.removeAttribute("data-photo-drop");
    // Keep just the confirmed path for reopening after enabling typing.
    path.value = "";
    picked = "";
    bound = null;
    if (trigger?.isConnected && trigger.getClientRects().length) trigger.focus({ preventScroll: true });
  });
  select.onchange = () => {
    if (pending) return;
    picked = select.value;
    bound = null;
    tell();
    update();
  };
  connect.onclick = () => {
    const target = targets().find(t => t.key === picked);
    if (!target || pending || saved || connect.disabled) return;
    tell();
    ctx.open(target);
    update();
  };

  function choose(files) {
    if (!dialog.open || pending || !files.length) return;
    forgetPath();
    release();
    const next = files[0];
    if (files.length !== 1 || !next.size || next.size > MAX || (next.type && !TYPES.includes(next.type))) {
      tell("Choose one still PNG, JPEG, WebP or GIF up to " + sizeText(MAX) + ".", true);
      return update();
    }
    tell("Preparing preview…");
    file = next;
    url = URL.createObjectURL(file);
    const id = revision;
    preview.onload = () => {
      if (id !== revision || !file || !preview.naturalWidth) return;
      const w = preview.naturalWidth, h = preview.naturalHeight;
      if (w * h > 40000000 || Math.max(w, h) > 32768) return preview.onerror();
      preview.hidden = false;
      ready = true;
      el("photo-choose").textContent = "Change photo";
      el("photo-formats").textContent = w + " × " + h + " · " + sizeText(file.size);
      tell();
      update();
    };
    preview.onerror = () => {
      if (id !== revision) return;
      release();
      tell("Cannot preview this image. Choose a still photo up to 40 megapixels.", true);
      update();
    };
    preview.src = url;
    update();
  }
  drop.onclick = () => input.click();
  input.onchange = () => choose([...input.files]);
  paste.onclick = async () => {
    const id = revision;
    try {
      for (const item of await navigator.clipboard.read()) {
        const type = item.types.find(type => TYPES.includes(type));
        if (!type) continue;
        const blob = await item.getType(type);
        if (id === revision) choose([blob]);
        return;
      }
    } catch {}
    if (id === revision) tell("Could not read a photo. Paste it here or choose a file.", true);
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
        const f = item.kind === "file" && item.getAsFile();
        if (f) files.push(f);
      }
      show(surface === terminal ? button : top);
      if (files.length) choose(files);
      else tell("Choose a photo or paste an image from the clipboard.", true);
    }
    surface.addEventListener("paste", accept, true);
    surface.addEventListener("drop", accept, true);
    surface.addEventListener("dragover", e => {
      if (!carries(e.dataTransfer)) return;
      e.preventDefault();
      e.stopPropagation();
      const allowed = surface !== terminal || !button.disabled;
      e.dataTransfer.dropEffect = allowed ? "copy" : "none";
      indicator.toggleAttribute("data-photo-drop", allowed);
    }, true);
    surface.addEventListener("dragleave", e => {
      if (!surface.contains(e.relatedTarget)) indicator.removeAttribute("data-photo-drop");
    });
  }

  function fail(message) {
    stop();
    if (!dialog.open) release();
    tell(message, true);
    update();
  }
  async function next(job) {
    if (!sameStream(job)) return fail("Choose a live session again.");
    const offset = job.offset;
    let data;
    try {
      data = encode(new Uint8Array(await file.slice(offset, offset + CHUNK).arrayBuffer()));
    } catch {
      if (job === pending) fail("The photo could not be read. Choose it again.");
      return;
    }
    if (job !== pending || !sameStream(job)) return;
    job.offset = Math.min(offset + CHUNK, job.size);
    progress.max = job.size;
    progress.value = job.offset;
    if (job.offset === job.size) tell("Waiting for " + job.machine + " to save the photo…");
    const { request, machine, session, stream, size } = job;
    if (!ctx.send("term_photo", { request, machine, session, stream, size, offset, data })) fail("Offline. Delivery not confirmed.");
  }
  share.onclick = () => {
    const active = live(targets());
    if (!ready || !active || active.key !== picked || ctx.current().stream !== bound
      || file.size > active.limit || pending || saved) return;
    const job = pending = { ...active, stream: bound, request: requestId(), offset: 0, size: file.size };
    job.timer = setTimeout(() => fail("Delivery not confirmed. The photo may already be on the computer."), 95000);
    tell("Sharing with " + active.label + "…");
    update();
    next(job);
  };
  copy.onclick = async () => {
    const item = saved;
    if (!item || !sameStream(item) || !validResult(item)) return update();
    try {
      await navigator.clipboard.writeText(item.path);
      if (item === saved) tell("Path copied.");
    } catch {
      if (item !== saved) return;
      path.focus();
      path.select();
      tell("Path selected. Copy it with your device’s copy command.");
    }
  };
  insert.onclick = () => {
    if (!saved || !sameStream(saved) || !validResult(saved) || !ctx.typing() || !safePath(saved.path)) return update();
    if (!ctx.insert(saved.path)) return tell("Could not insert the path. Check the session.", true);
    dialog.close();
  };
  el("photo-another").onclick = () => {
    forgetPath();
    tell();
    update();
    drop.focus();
  };

  function frame(type, p) {
    const job = pending;
    if (!job || job.request !== p.request || !sameStream(job)) return;
    if (type === "term_photo_failed") return fail(p.message || "The photo could not be shared.");
    if (p.stream !== job.stream) return;
    if (type === "term_photo_next" && p.offset === job.offset && p.offset < job.size) return next(job);
    if (type !== "term_photo_ready" || job.offset !== job.size || !matches(job, p)) return;
    if (!validResult(p)) return fail("No usable path was confirmed. Check the session.");
    stop();
    release();
    saved = { ...job, path: p.path, expires: p.expires };
    if (p.expires) clock = setTimeout(update, Math.max(0, p.expires * 1000 - Date.now() + 10));
    tell();
    update();
    if (dialog.open) copy.focus({ preventScroll: true });
  }
  return { update, frame };
}
