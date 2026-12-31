// Files shown with a message: previews, the image viewer, downloads and
// removal. Bytes come only through an authenticated request and live in a
// temporary object URL. It is released when the message leaves the page, the
// room changes, or the file expires or is removed.
import { button, el, node, uuid } from "./dom.js?v=100";
import { address, attachCopy, countText, erase, isRaster, load, sizeText } from "./files.js?v=100";
import { isUuid } from "./links.js?v=100";
import { linkedFiles, missingFiles, OUTPUTS } from "./reports.js?v=100";

const AUTO = 2 * 1024 * 1024; // larger images load when they are opened
const STATES = {
  available: "", missing: "Missing on the server. It cannot be opened.",
  removed: "Removed", expired: "Expired", unavailable: "Not available",
};

// ctx: room(), rooms(), supports(name), online(), isOpen(room), token(), when(iso),
// refresh() for a new snapshot, notice(text).
export function createFileCards(ctx) {
  const cards = new Set(), thumbs = new Map(); // file id to { url, state, stop }
  const viewer = el("file-viewer"), image = el("viewer-image"), dialog = el("file-dialog");
  const line = [];
  let loading = 0, timer, viewing = null, asking = null;

  // Expiry counts on this page too, before the next snapshot says so.
  function stateOf(file) {
    if (["removed", "expired"].includes(file.status)) return file.status;
    if (!["available", "missing"].includes(file.status) || !isUuid(file.id)) return "unavailable";
    if (file.expires_at === null) return file.status;
    const end = Date.parse(file.expires_at);
    if (!Number.isFinite(end)) return "unavailable";
    return end <= Date.now() ? "expired" : file.status;
  }
  // The same file in the newest snapshot. A removed file has no id any more,
  // so its place in the note finds it.
  function current(c) {
    const r = ctx.rooms().find(item => item.id === c.room), post = r?.messages.find(m => m.id === c.message);
    // A new copy can replace an expired one or move to another position.
    const file = c.linked ? (Array.isArray(post?.artifacts) && post.artifacts.find(f => f?.id === c.file.id && f.source_url === c.file.source_url))
      : post?.attachments?.[c.index];
    return { r, file, state: file ? stateOf(file) : "unavailable" };
  }
  const blocked = () => !ctx.online() ? "Offline" : !ctx.supports("room_files") ? "Room files are unavailable. Check your sign-in and server settings." : "";
  const gone = state => state === "expired" ? "This file has expired." : state === "removed" ? "This file was removed." : "This file is not available any more.";
  // Fetch one file and check that it is still offered once it arrived.
  async function fetched(c, preview, signal) {
    if (c.linked && current(c).state !== "available") throw Error(gone("unavailable"));
    const { parts, type } = await load(address(c.room, c.file.id, preview), ctx.token(), c.file.size_bytes, signal);
    const { state } = current(c);
    if (state !== "available") throw Error(gone(state));
    if (preview && !isRaster(type)) throw Error("This image cannot be shown. Download it instead.");
    return new Blob(parts, { type: preview ? type : "application/octet-stream" });
  }
  const failed = e => { if (["unavailable", "not_found"].includes(e.code)) ctx.refresh(); };

  // ---------- previews ----------
  const watcher = window.IntersectionObserver && new IntersectionObserver(entries => {
    for (const { isIntersecting, target } of entries) if (isIntersecting) {
      watcher.unobserve(target);
      const c = [...cards].find(item => item.thumb === target);
      if (c && !thumbs.has(c.file.id)) line.push(c);
    }
    pump();
  }, { root: el("history"), rootMargin: "200px" });
  function pump() {
    if (blocked()) return;
    while (loading < 2 && line.length) {
      const c = line.shift();
      if (cards.has(c) && c.el.isConnected && !thumbs.has(c.file.id) && stateOf(c.file) === "available") picture(c);
    }
  }
  async function picture(c) {
    const stop = new AbortController(), entry = { state: "loading", stop, url: "" };
    thumbs.set(c.file.id, entry);
    loading++;
    update();
    try {
      const blob = await fetched(c, true, stop.signal);
      if (thumbs.get(c.file.id) === entry) Object.assign(entry, { url: URL.createObjectURL(blob), state: "ready" });
    } catch (e) {
      if (thumbs.get(c.file.id) === entry) {
        Object.assign(entry, { state: "failed", why: e.message });
        failed(e);
      }
    } finally {
      loading--;
      update();
      pump();
    }
    return entry;
  }
  function forget(id) {
    const entry = thumbs.get(id);
    if (!entry) return;
    thumbs.delete(id);
    entry.stop.abort();
    if (entry.url) URL.revokeObjectURL(entry.url);
  }

  // ---------- viewer ----------
  // item: key, name, from (the button to return to), and either url or the
  // card of a stored file.
  function show(item) {
    viewing = item;
    el("viewer-title").textContent = item.name;
    el("viewer-save").hidden = !item.card;
    paint("");
    if (!viewer.open) viewer.showModal();
    el("viewer-close").focus({ preventScroll: true });
    if (item.url) paint(item.url);
  }
  function paint(url, why = "") {
    if (url) {
      if (image.getAttribute("src") !== url) image.src = url;
    } else image.removeAttribute("src");
    image.hidden = !url;
    image.alt = viewing ? viewing.name : "";
    if (el("viewer-note").textContent !== why) el("viewer-note").textContent = why;
  }
  image.onerror = () => {
    if (!viewing || !image.getAttribute("src")) return;
    viewing.bad = "This browser cannot show the image." + (viewing.card ? " Download it instead." : "");
    paint("", viewing.bad);
  };
  function open(c) {
    const entry = thumbs.get(c.file.id);
    show({ key: c.file.id, name: c.file.filename, card: c, from: c.thumb });
    if (entry?.state === "failed") forget(c.file.id);
    if (!thumbs.has(c.file.id) && !blocked()) picture(c);
    else look();
  }
  // Keep the open viewer true to the newest state of its file.
  function look() {
    if (!viewing?.card) return;
    const { state } = current(viewing.card), entry = thumbs.get(viewing.key);
    el("viewer-save").disabled = state !== "available" || !!blocked() || viewing.card.saving;
    if (state !== "available") return paint("", gone(state));
    if (viewing.bad) paint("", viewing.bad);
    else if (entry?.state === "ready") paint(entry.url, viewing.card.note);
    else paint("", entry?.state === "failed" ? entry.why : entry ? "Loading the image…" : blocked());
  }
  el("viewer-close").onclick = () => viewer.close();
  el("viewer-save").onclick = () => { if (viewing?.card) save(viewing.card); };
  viewer.addEventListener("close", () => {
    const { from, key, card } = viewing || {};
    viewing = null;
    paint("");
    back(from, card, key);
    update();
  });
  // Focus returns to the button that opened the window, or to its message if
  // the message was drawn again meanwhile.
  function back(from, card, key) {
    const again = card && [...cards].find(c => c.file.id === key && c.el.isConnected)?.thumb;
    const turn = card && [...el("history").querySelectorAll(".turn")].find(t => t.dataset.message === card.message);
    [from, again, turn, el(card ? "history" : "draft")].find(item => item?.isConnected && item.getClientRects().length)?.focus({ preventScroll: true });
  }

  // ---------- downloads ----------
  async function save(c) {
    if (c.saving || blocked()) return;
    c.saving = true;
    c.note = "Downloading…";
    update();
    try {
      const blob = await fetched(c, false), link = node("a");
      link.href = URL.createObjectURL(blob);
      link.download = c.file.filename;
      link.click();
      // Some browsers read the address a moment later.
      setTimeout(() => URL.revokeObjectURL(link.href), 10000);
      c.note = "";
    } catch (e) {
      c.note = e.message;
      failed(e);
    }
    c.saving = false;
    // The message may have been drawn again during the download.
    for (const other of cards) if (other.file.id === c.file.id) other.note = c.note;
    update();
  }

  // ---------- owner copies of links in a message ----------
  const input = el("artifact-input");
  let picking, uploading = false;
  function target(room, message) {
    const r = ctx.room();
    if (blocked() || !ctx.supports("room_artifacts") || !isUuid(room) || !isUuid(message) || r?.id !== room || !ctx.isOpen(r)) return;
    return r.messages.find(m => m.id === message);
  }
  function choices(room, message) {
    const post = target(room, message);
    return !uploading && post && missingFiles(post);
  }
  input.onchange = async () => {
    const files = [...input.files], chosen = picking;
    input.value = "";
    picking = null;
    if (!chosen || !files.length || uploading) return;
    const { room, message, names } = chosen, post = target(room, message);
    if (!post) return ctx.notice("The message is no longer available for attachments.");
    const kept = new Set((Array.isArray(post.artifacts) ? post.artifacts : []).map(f => f?.source_url));
    const seen = new Set(), duplicates = new Set();
    for (const f of files) (seen.has(f.name) ? duplicates : seen).add(f.name);
    let done = 0, problem = "";
    uploading = true;
    try {
      for (const file of files) {
        const url = names.get(file.name), current = target(room, message);
        if (!current) {
          problem = "The room or message changed. Check the message before trying again.";
          break;
        }
        if (!url || duplicates.has(file.name) || missingFiles(current).get(file.name) !== url) {
          problem ||= "Choose one file per missing link with the exact same filename.";
          continue;
        }
        if (!kept.has(url) && kept.size >= OUTPUTS) {
          problem ||= "A message can hold up to " + OUTPUTS + " linked files.";
          continue;
        }
        ctx.notice("Attaching “" + file.name + "”…");
        try {
          await attachCopy(room, message, url, file, ctx.token());
          kept.add(url);
          done++;
        } catch (e) {
          problem = "Could not confirm “" + file.name + "”. " + e.message;
          if (["unconfirmed", "unauthorized", "not_found", "room_closed"].includes(e.code)) break;
        }
      }
    } finally {
      uploading = false;
      if (ctx.online()) ctx.refresh();
      ctx.notice(countText(done) + " attached." + (problem ? " " + countText(files.length - done) + " skipped or unconfirmed. " + problem : ""));
    }
  };

  // ---------- removal ----------
  function ask(c) {
    const { r } = current(c);
    if (blocked() || !ctx.isOpen(r)) return;
    asking = { card: c, id: uuid(), state: "asking", note: "" };
    el("file-title").textContent = "Remove “" + c.file.filename + "”?";
    el("file-warning").textContent = "This deletes the file from “" + r.title + "” for everyone. The note and its text stay. Copies someone already downloaded are not affected.";
    dialog.showModal();
    el("file-keep").focus();
    check();
  }
  function check() {
    if (!asking) return;
    const { card, state } = asking, { r, state: now } = current(card);
    if (state !== "sending" && ctx.online()) {
      const done = now === "removed" && state === "unconfirmed";
      if (done || !["available", "missing"].includes(now) || !ctx.isOpen(r)) {
        dialog.close();
        if (!done) ctx.notice(now === "available" || now === "missing" ? "The room is not open any more, so the file was not removed." : gone(now) + " Nothing else was changed.");
        return;
      }
    }
    el("file-confirm").disabled = state === "sending" || !!blocked();
    el("file-keep").disabled = state === "sending";
    el("file-confirm").textContent = state === "unconfirmed" ? "Retry" : "Remove file";
    el("file-keep").textContent = state === "unconfirmed" ? "Close" : "Keep file";
    const words = state === "sending" ? "Removing…" : asking.note || blocked();
    if (el("file-result").textContent !== words) el("file-result").textContent = words;
  }
  el("file-keep").onclick = () => dialog.close();
  el("file-confirm").onclick = async () => {
    const job = asking;
    if (!job || job.state === "sending" || blocked()) return;
    const doubt = job.state === "unconfirmed";
    job.state = "sending";
    check();
    try {
      await erase(job.card.room, job.card.file.id, ctx.token(), job.id);
      ctx.refresh();
      if (asking === job) dialog.close();
    } catch (e) {
      // After a lost answer, "not available" is what a finished removal looks like.
      const fresh = e.code === "stale_request";
      if (fresh) job.id = uuid();
      job.state = !fresh && (doubt || e.code === "unconfirmed") ? "unconfirmed" : "asking";
      job.note = e.message;
      if (e.code !== "unconfirmed") ctx.refresh();
    }
    check();
  };
  dialog.addEventListener("cancel", e => { if (asking?.state === "sending") e.preventDefault(); });
  dialog.addEventListener("close", () => {
    const card = asking?.card;
    asking = null;
    if (card) back(card.remove, card, card.file.id);
  });

  // ---------- cards ----------
  function card(file, room, message, index) {
    const linked = index === undefined, tile = linked && file.preview;
    const box = tile ? node("li", null, "linked-image") : linked ? node("div", null, "file-card linked-file") : node("li", null, "file-card");
    const c = { file, room, message, index, linked, el: box, note: "" };
    const name = typeof file.filename === "string" && file.filename ? file.filename : "Unnamed file";
    if (file.preview === true && isUuid(file.id)) {
      c.thumb = button("", () => open(c), "file-thumb");
      c.thumb.setAttribute("aria-label", "View " + name);
      c.img = node("img");
      c.img.alt = "";
      c.img.onerror = () => {
        const entry = thumbs.get(file.id);
        if (!entry || !c.img.getAttribute("src")) return;
        Object.assign(entry, { state: "failed", why: "This browser cannot show the image. Download it instead." });
        update();
      };
      c.hint = node("span");
      c.thumb.append(c.img, c.hint);
      c.el.append(c.thumb);
    }
    // Gallery tiles use the viewer's Download. Only note uploads can be removed.
    if (!tile) {
      c.meta = node("small");
      c.status = node("small", null, "file-note");
      c.status.setAttribute("role", "status");
      c.save = button("Download", () => save(c), "file-save");
      c.save.setAttribute("aria-label", "Download " + name);
      const info = node("div", null, "file-info"), title = node("strong", name);
      title.title = name;
      info.append(title, c.meta, c.status);
      box.append(info);
      if (linked) box.append(c.save);
      else {
        const acts = node("div", null, "file-acts");
        c.remove = button("Remove", () => ask(c), "file-remove");
        c.remove.setAttribute("aria-label", "Remove " + name + " from the room");
        acts.append(c.save, c.remove);
        info.append(acts);
      }
    }
    cards.add(c);
    if (linked) refreshCard(c); // Work can open without redrawing the room.
    if (c.thumb && file.size_bytes <= AUTO) watcher?.observe(c.thumb);
    return c.el;
  }
  function refreshCard(c) {
    const state = stateOf(c.file), off = blocked(), live = state === "available";
    c.el.dataset.status = state;
    if (c.linked) c.el.hidden = !live;
    if (c.save) {
      const end = !live ? STATES[state] : c.file.expires_at === null ? "No expiry" : "Expires " + ctx.when(c.file.expires_at);
      const words = [sizeText(c.file.size_bytes), end].join(" · ");
      if (c.meta.textContent !== words) c.meta.textContent = words;
      c.save.hidden = !live;
      c.save.disabled = !!off || !!c.saving;
      c.save.title = off;
      const note = live ? c.note : "";
      if (c.status.textContent !== note) c.status.textContent = note;
    }
    if (c.remove) {
      const r = ctx.rooms().find(item => item.id === c.room);
      c.remove.hidden = !["available", "missing"].includes(state) || !ctx.isOpen(r);
      c.remove.disabled = !!off;
      c.remove.title = off;
    }
    if (!live) forget(c.file.id);
    if (!c.thumb) return;
    c.thumb.hidden = !live;
    const entry = thumbs.get(c.file.id);
    c.thumb.disabled = !!off && entry?.state !== "ready";
    c.thumb.title = entry?.state === "failed" ? entry.why : off || c.file.filename;
    if (entry?.state === "ready") {
      if (c.img.getAttribute("src") !== entry.url) c.img.src = entry.url;
    } else c.img.removeAttribute("src");
    c.img.hidden = entry?.state !== "ready";
    c.hint.textContent = entry?.state === "ready" ? "" : entry?.state === "loading" ? "Loading…" : entry?.state === "failed" ? "No preview" : "View image";
  }
  // Runs with every redraw, when a transfer ends, and when a file expires.
  function update() {
    clearTimeout(timer);
    let next = Infinity;
    for (const c of cards) {
      if (!c.el.isConnected) {
        cards.delete(c);
        if (c.thumb) watcher?.unobserve(c.thumb);
      }
    }
    const kept = new Set([...cards].map(c => c.file.id));
    if (viewing?.card && current(viewing.card).state === "available") kept.add(viewing.key);
    for (const id of thumbs.keys()) if (!kept.has(id)) forget(id);
    for (const c of cards) {
      refreshCard(c);
      if (stateOf(c.file) === "available" && c.file.expires_at !== null) next = Math.min(next, Date.parse(c.file.expires_at) - Date.now());
    }
    look();
    check();
    pump();
    if (next < Infinity) timer = setTimeout(update, Math.min(Math.max(next, 0) + 50, 60000));
  }

  return {
    update,
    canAttach: (room, message) => !!choices(room, message)?.size,
    attach(room, message) {
      const names = choices(room, message);
      if (!names?.size) return ctx.notice("No matching links need a copy in this message.");
      picking = { room, message, names };
      input.click();
    },
    download: (file, room, message) => card(file, room, message),
    // The files of a message, or null. The caller puts the list on the page
    // and calls update() after that.
    list(m, room) {
      const notes = Array.isArray(m.attachments) && m.attachments.length, files = linkedFiles(m);
      if (!notes && !files.size) return null;
      const out = document.createDocumentFragment();
      if (notes) {
        const list = node("ul", null, "turn-files");
        list.setAttribute("aria-label", "Files in this note");
        list.append(...m.attachments.flatMap((f, i) => f && typeof f === "object" ? [card(f, room.id, m.id, i)] : []));
        out.append(list);
      }
      if (files.size) {
        const gallery = node("ul", null, "file-gallery");
        gallery.setAttribute("aria-label", "Images in this message. Open an image to view or download it.");
        for (const f of files.values()) (f.preview ? gallery : out).append(card(f, room.id, m.id));
        if (gallery.childElementCount) out.append(gallery);
      }
      return out;
    },
    view: show,
    // A picked file was removed or sent, so its preview goes too.
    unview(key) { if (viewing?.key === key) viewer.close(); },
  };
}
