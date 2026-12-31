// Files picked for the next note of each room. They stay in this tab's memory
// and leave it only through the Add note button. They never go to an agent, a
// terminal or another room. A lost answer is never read as success: Retry
// repeats the same request, so the server cannot add a second note.
import { button, el, node, uuid } from "./dom.js?v=102";
import { address, countText, fileHeaders, isRaster, limitsOf, limitText, nameProblem, parse, refusal, retention, sameFile, sizeText } from "./files.js?v=102";
import { isUuid } from "./links.js?v=102";

const STALL = 30000, ANSWER = 60000;
// A short label in place of a preview, such as PDF.
const kind = name => {
  const item = node("span", (/\.([a-z0-9]{1,4})$/i.exec(name)?.[1] || "File").toUpperCase(), "file-kind");
  item.setAttribute("aria-hidden", "true");
  return item;
};
const CHECK = "Your note and files are still here. Check the room before you add them again. The note may already be there.";
const many = files => files.length === 1 ? "this file" : "these " + files.length + " files";

// ctx: room(), supports(name), online(), locked(), isOpen(room), token(),
// changed() after any change here, sent(room id, job) once a note is saved,
// refresh() for a new snapshot, view(file) and unview(key) for the viewer.
export function createTray(ctx) {
  const form = el("room-compose"), draft = el("draft"), input = el("room-file-input"), attach = el("attach-files");
  const box = el("note-files"), bar = el("file-status"), text = el("file-text"), progress = el("file-progress");
  const trays = new Map(); // room id to { files, job, last, say, reading, queue }
  const shown = new Map(); // picked file to the object URL of its preview
  let limits = null, drawn;

  const here = () => trays.get(ctx.room()?.id);
  function tray(id) {
    if (!trays.has(id)) trays.set(id, { files: [], job: null, last: null, say: "", reading: 0, queue: Promise.resolve() });
    return trays.get(id);
  }
  const settling = t => !!t?.job && t.job.state !== "refused";
  const total = files => files.reduce((n, f) => n + f.file.size, 0);

  // Why files cannot be added at all, or an empty string.
  function why() {
    if (limits) return "";
    if (!ctx.online()) return "Offline. Files can be added when Tether is connected.";
    return ctx.supports("room_member_invite") ? "This Tether server does not take files in notes yet. Update it to use them."
      : "Files in notes need Tailscale sign-in or a private server.auth_token and a server version that supports them.";
  }

  // ---------- picking ----------
  function tell(t, message) {
    t.say = message;
    ctx.changed();
  }
  function add(id, list) {
    const files = [...list], t = tray(id);
    if (!files.length) return;
    if (why()) return tell(t, why());
    if (settling(t)) return tell(t, "Nothing was attached. Finish or cancel the current upload first.");
    t.say = "";
    t.reading++;
    ctx.changed();
    // One batch after another, so two quick drops cannot pass the limits.
    t.queue = t.queue.then(() => take(id, t, files)).finally(() => {
      t.reading--;
      ctx.changed();
    });
  }
  // The bytes are copied now. A retry then sends exactly what was picked, even
  // if the file on disk changes or goes away.
  async function take(id, t, files) {
    const refused = [];
    let left = 0;
    for (const source of files) {
      if (trays.get(id) !== t || !limits) return;
      if (t.files.length >= limits.files) {
        left++;
        continue;
      }
      const name = "“" + source.name + "” ", bad = nameProblem(source.name);
      if (bad) refused.push(name + bad);
      else if (!source.size) refused.push(name + "is empty or a folder.");
      else if (source.size > limits.file_bytes) refused.push(name + "is too large. Each file can be up to " + limitText(limits.file_bytes) + ".");
      else if (total(t.files) + source.size > limits.post_bytes) refused.push(name + "does not fit. One note can hold " + limitText(limits.post_bytes) + ".");
      else {
        let file;
        try { file = new File([await source.arrayBuffer()], source.name, { type: source.type }); } catch {}
        if (file?.size !== source.size) refused.push(name + "could not be read. It may have moved, or it is a folder.");
        else {
          let twin = false;
          for (const f of t.files) twin ||= await sameFile(f.file, file);
          if (twin) refused.push(name + "is already attached.");
          else if (trays.get(id) === t) t.files.push({ key: uuid(), file });
        }
      }
    }
    if (left) refused.push("One note can hold " + countText(limits.files) + ", so " + left + (left === 1 ? " was" : " were") + " left out.");
    t.say = refused.slice(0, 4).join(" ") + (refused.length > 4 ? " " + (refused.length - 4) + " more were not attached." : "");
  }
  function drop(t, item) {
    if (settling(t)) return;
    const at = t.files.indexOf(item);
    t.files = t.files.filter(f => f !== item);
    t.say = "";
    ctx.unview(item.key);
    ctx.changed();
    (box.querySelectorAll(".drop-file")[Math.min(at, t.files.length - 1)] || attach).focus({ preventScroll: true });
  }

  // The chosen files belong to the room where the picker was opened.
  let picking;
  attach.onclick = () => {
    const r = ctx.room();
    if (!r || !ctx.isOpen(r)) return;
    if (why() || settling(here())) return tell(tray(r.id), why() || "Finish or cancel the current upload first.");
    picking = r.id;
    input.click();
  };
  input.onchange = () => {
    const files = [...input.files];
    input.value = "";
    if (trays.has(picking) || ctx.room()?.id === picking) add(picking, files);
  };
  const ready = () => ctx.isOpen(ctx.room()) && ctx.supports("room_note") && !form.hidden;
  // Text on the clipboard still goes into the message box by itself.
  draft.addEventListener("paste", e => {
    const files = [...e.clipboardData?.files || []];
    if (!files.length || !ready()) return;
    if (!e.clipboardData.getData("text/plain")) e.preventDefault();
    add(ctx.room().id, files);
  });
  // A file dropped beside the message box must not replace the page, which
  // would lose the draft. Dragged text is left to the browser.
  const zone = el("rooms-view"), carries = e => [...e.dataTransfer?.types || []].includes("Files");
  const over = on => form.toggleAttribute("data-drop", on);
  zone.addEventListener("dragover", e => {
    if (!carries(e)) return;
    e.preventDefault();
    const target = ready() && form.contains(e.target);
    e.dataTransfer.dropEffect = target ? "copy" : "none";
    over(ready());
  });
  zone.addEventListener("dragleave", e => { if (!zone.contains(e.relatedTarget)) over(false); });
  zone.addEventListener("drop", e => {
    over(false);
    if (!carries(e)) return;
    e.preventDefault();
    if (ready() && form.contains(e.target)) add(ctx.room().id, e.dataTransfer.files);
  });

  // ---------- sending ----------
  // Why the note cannot go out now, or an empty string.
  function problem(t = here()) {
    if (!t?.files.length) return "";
    if (t.reading) return "Reading files…";
    if (settling(t)) return "";
    if (ctx.online() && why()) return why() + " Remove the files to add only the text.";
    if (limits && (t.files.length > limits.files || total(t.files) > limits.post_bytes || t.files.some(f => f.file.size > limits.file_bytes))) {
      return "The server now accepts less: " + countText(limits.files) + ", " + limitText(limits.file_bytes) + " each and " + limitText(limits.post_bytes) + " in one note. Remove some files.";
    }
    return "";
  }
  // extra goes back to sent(): what to clear once the note is saved.
  function post(words, extra) {
    const r = ctx.room(), t = here(), last = t?.last;
    if (!t?.files.length || settling(t) || problem(t) || ctx.locked() || !ctx.isOpen(r)) return;
    const again = last && last.text === words && last.files.length === t.files.length && last.files.every((f, i) => f === t.files[i]);
    t.say = "";
    t.job = t.last = { id: again ? last.id : uuid(), doubt: !!again && last.doubt, text: words, files: [...t.files], extra };
    transmit(r.id, t);
  }
  function transmit(id, t) {
    const { job } = t, body = new FormData(), xhr = new XMLHttpRequest();
    body.append("request_id", job.id);
    if (job.text) body.append("text", job.text);
    for (const { file } of job.files) body.append("files", file, file.name);
    Object.assign(job, { xhr, state: "sending", part: 0, message: "" });
    const mine = run => e => { if (t.job === job && job.xhr === xhr) run(e); };
    const wait = ms => {
      clearTimeout(job.timer);
      job.timer = setTimeout(mine(() => {
        lose(t, "Tether did not answer.");
        xhr.abort();
      }), ms);
    };
    xhr.upload.onprogress = mine(e => {
      job.part = e.lengthComputable && e.total ? e.loaded / e.total : 0;
      wait(STALL);
      meter(t);
    });
    // Everything has left, so from here only the server knows the outcome.
    xhr.upload.onload = mine(() => {
      job.state = "saving";
      wait(ANSWER);
      ctx.changed();
    });
    xhr.onload = mine(() => answer(id, t, xhr.status, parse(xhr.responseText)));
    xhr.onerror = mine(() => lose(t, "The connection was lost."));
    wait(STALL);
    try {
      xhr.open("POST", address(id));
      for (const [key, value] of Object.entries(fileHeaders(ctx.token(), true))) xhr.setRequestHeader(key, value);
      xhr.send(body);
    } catch {
      return refuse(t, refusal(403));
    }
    ctx.changed();
  }
  function settle(t, state, message) {
    clearTimeout(t.job.timer);
    Object.assign(t.job, { xhr: null, state, message });
    ctx.changed();
  }
  function lose(t, reason) {
    t.job.doubt = true;
    settle(t, "unconfirmed", reason);
  }
  // After a lost answer, a refusal of the retry says nothing about the first try.
  function refuse(t, { code, text: reason }) {
    if (code === "stale_request") {
      t.last = null;
      settle(t, "review", "");
    } else settle(t, t.job.doubt ? "unconfirmed" : "refused", reason);
  }
  function answer(id, t, status, body) {
    const { job } = t;
    if (status !== 200 && status < 500 && status > 0) {
      const no = refusal(status, body);
      refuse(t, no);
      if (["stale_request", "room_closed", "not_found"].includes(no.code)) ctx.refresh();
      return;
    }
    if (status !== 200 || body?.request_id !== job.id || body.room_id !== id || !isUuid(body.message_id)) {
      return lose(t, status === 200 ? "The answer could not be read." : "The server could not confirm the note.");
    }
    clearTimeout(job.timer);
    t.files = t.files.filter(f => !job.files.includes(f));
    t.job = t.last = null;
    t.say = "";
    for (const f of job.files) ctx.unview(f.key);
    ctx.sent(id, job.extra, body.message_id);
  }
  const act = run => () => {
    const t = here();
    if (t) run(t, ctx.room().id);
  };
  el("file-cancel").onclick = act(t => {
    if (!t.job?.xhr) return;
    const { xhr, state } = t.job;
    // With every byte sent, the server may be saving the note already.
    if (state === "saving" || t.job.part >= 1) lose(t, "You stopped waiting for the answer.");
    else {
      clearTimeout(t.job.timer);
      // An earlier try may have reached the room before its answer was lost.
      t.say = t.job.doubt ? CHECK : "Upload canceled. Your note and files are still here.";
      t.job = null;
    }
    xhr.abort();
    ctx.changed();
    if (!t.job) attach.focus({ preventScroll: true });
  });
  el("file-retry").onclick = act((t, id) => {
    if (t.job?.state === "unconfirmed" && !ctx.locked() && !why() && ctx.isOpen(ctx.room())) transmit(id, t);
  });
  el("file-stop").onclick = act(t => {
    if (!["unconfirmed", "review"].includes(t.job?.state)) return;
    const doubt = t.job.state === "unconfirmed";
    t.job = null;
    t.say = doubt ? CHECK : "";
    ctx.changed();
    attach.focus({ preventScroll: true });
  });
  el("file-dismiss").onclick = act(t => {
    if (t.job?.state === "refused") t.job = null;
    t.say = "";
    ctx.changed();
    draft.focus({ preventScroll: true });
  });

  // ---------- drawing ----------
  function meter(t) {
    if (t !== here()) return;
    const saving = t.job.state === "saving", part = Math.floor(t.job.part * 100);
    if (saving) progress.removeAttribute("value");
    else progress.value = part;
    progress.setAttribute("aria-label", saving ? "Saving the note" : "Upload progress");
    el("file-part").textContent = saving ? "" : part + "%";
  }
  function release(keep) {
    for (const [item, url] of shown) if (!keep.includes(item)) {
      URL.revokeObjectURL(url);
      shown.delete(item);
    }
  }
  function row(t, item, fixed) {
    const line = node("li", null, "note-file"), { file } = item, info = node("div", null, "file-info");
    line.dataset.file = item.key;
    if (isRaster(file.type)) {
      if (!shown.has(item)) shown.set(item, URL.createObjectURL(file));
      const url = shown.get(item), thumb = button("", () => ctx.view({ key: item.key, name: file.name, url, from: thumb }), "file-thumb"), img = node("img");
      img.alt = "";
      img.src = url;
      img.onerror = () => thumb.replaceWith(kind(file.name));
      thumb.setAttribute("aria-label", "View " + file.name);
      thumb.append(img);
      line.append(thumb);
    } else line.append(kind(file.name));
    info.append(node("strong", file.name), node("small", sizeText(file.size)));
    info.firstChild.title = file.name;
    const remove = button("Remove", () => drop(t, item), "drop-file");
    remove.setAttribute("aria-label", "Remove " + file.name);
    remove.disabled = fixed;
    line.append(info, remove);
    return line;
  }
  function status(t) {
    const job = t?.job, state = job?.state;
    if (state === "sending") return ["sending", "Uploading " + countText(job.files.length) + "…"];
    if (state === "saving") return ["saving", "Uploaded. Waiting for Tether to save the note…"];
    if (state === "unconfirmed") return ["unconfirmed", job.message + " The note may already be in the room. Retry repeats the same note with " + many(job.files) + ", so it is never added twice."];
    if (state === "review") return ["review", "Tether cannot match this retry to the room any more. Check whether the note is already there before you add it as a new one."];
    if (state === "refused") return ["note", job.message + " Nothing was added. Your note and files are still here."];
    return t?.say ? ["note", t.say] : t?.reading ? ["note", "Reading files…"] : ["", ""];
  }
  function render() {
    const r = ctx.room(), t = here(), files = t?.files || [], fixed = settling(t), off = why();
    if (attach.getAttribute("aria-disabled") !== String(!!off || fixed)) attach.setAttribute("aria-disabled", String(!!off || fixed));
    attach.title = off || (limits ? "Attach, paste or drop files. Up to " + limitText(limits.file_bytes) + " each and " + limitText(limits.post_bytes) + " per note." : "");
    const [state, words] = status(t);
    const key = JSON.stringify([r?.id, files.map(f => f.key), fixed, limits]);
    if (key !== drawn) {
      drawn = key;
      release(files);
      box.hidden = !files.length;
      el("file-list").replaceChildren(...files.map(f => row(t, f, fixed)));
      el("file-count").textContent = limits ? files.length + " of " + countText(limits.files) + " · " + sizeText(total(files)) + " of " + limitText(limits.post_bytes) : countText(files.length);
      el("file-audience").textContent = "Files go into a note, for people signed in to this Tether. Agents, invited sessions and their command line tools can read only the text of the note, never the files."
        + retention(limits);
    }
    bar.hidden = !state;
    bar.dataset.state = state;
    // An unchanged message is not announced again.
    if (text.textContent !== words) text.textContent = words;
    const busy = ["sending", "saving"].includes(state), stuck = !ctx.online() || !!off || ctx.locked();
    progress.hidden = el("file-part").hidden = !busy;
    if (busy) meter(t);
    el("file-cancel").hidden = !busy;
    el("file-cancel").textContent = state === "saving" ? "Stop waiting" : "Cancel upload";
    el("file-retry").hidden = state !== "unconfirmed";
    el("file-retry").disabled = stuck;
    el("file-stop").hidden = !["unconfirmed", "review"].includes(state);
    el("file-stop").textContent = state === "review" ? "I checked the room" : "Stop retrying";
    el("file-dismiss").hidden = state !== "note" || (!!t?.reading && !t.say);
  }

  return {
    render, post, problem,
    count: id => (id ? trays.get(id) : here())?.files.length || 0,
    settling: () => settling(here()),
    // From a snapshot that lists features. Broadcasts do not change this.
    accept(value) { limits = ctx.supports("room_files") ? limitsOf(value) : null; },
    forget(ids) {
      for (const [id, t] of trays) {
        if (ids.has(id)) continue;
        trays.delete(id);
        const xhr = t.job?.xhr;
        clearTimeout(t.job?.timer);
        t.job = null;
        for (const f of t.files) ctx.unview(f.key);
        release([...shown.keys()].filter(f => !t.files.includes(f)));
        xhr?.abort();
      }
    },
  };
}
