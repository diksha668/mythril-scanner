// Server and file text is only ever written with textContent, never innerHTML.
"use strict";

const API = "/api/v1";
const MAX_BYTES = 512 * 1024;

// Every file gets one full scan; execution_timeout is in seconds (0 would mean no limit)
const FULL = { tx_count: 2, execution_timeout: 300 };
const MAX_FILES = 200;
const $ = (id) => document.getElementById(id);

let selected = []; // [{ name, file, text }]
let busy = false;
const cache = new Map(); // finished full scans from this page visit

// Scan history from the old "Fix check" feature; free that browser storage
try { localStorage.removeItem("mythril.history"); } catch { /* storage off */ }

function setStatus(text, isError = false) {
  $("status").textContent = text;
  $("status").classList.toggle("error", isError);
}

function add(parent, tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  parent.append(node);
  return node;
}

function clearResult() {
  $("results").replaceChildren();
}

function showPreview(index) {
  $("preview").textContent = selected[index].text;
  $("preview").scrollTop = 0;
  [...$("file-list").children].forEach((button, i) =>
    button.setAttribute("aria-pressed", String(i === index)));
}

// Files sit side by side (4 visible); the arrow buttons scroll to the rest
function updateMore() {
  const list = $("file-list");
  const hidden = list.scrollWidth - list.clientWidth;
  $("files-prev").hidden = list.scrollLeft <= 1;
  $("files-next").hidden = hidden - list.scrollLeft <= 1;
}
$("file-list").addEventListener("scroll", updateMore);
window.addEventListener("resize", updateMore);
for (const [id, dir] of [["files-prev", -1], ["files-next", 1]]) {
  $(id).addEventListener("click", () =>
    $("file-list").scrollBy({ left: dir * $("file-list").clientWidth, behavior: "smooth" }));
}

// A new choice of files replaces the earlier one
async function takeFiles(fileList) {
  const files = [...(fileList || [])];
  if (!files.length || busy) return;
  selected = [];
  $("scan").disabled = true;
  $("preview-box").hidden = true;
  $("file-list").replaceChildren();
  clearResult();
  $("file-name").textContent = "or drag and drop them here";

  const skipped = [];
  const accepted = [];
  for (const file of files) {
    if (!/\.sol$/i.test(file.name)) skipped.push(`${file.name}: not a .sol file`);
    else if (file.size > MAX_BYTES) skipped.push(`${file.name}: larger than 512 KB`);
    else if (accepted.length === MAX_FILES) skipped.push(`${file.name}: only ${MAX_FILES} files at a time`);
    else accepted.push(file);
  }
  const note = skipped.length ? `\nSkipped:\n${skipped.join("\n")}` : "";
  if (!accepted.length) return setStatus(`No file to scan.${note}`, true);

  selected = await Promise.all(accepted.map(async (file) => ({ name: file.name, file, text: await file.text() })));
  const count = selected.length === 1 ? selected[0].name : `${selected.length} files selected`;
  $("file-name").textContent = count;
  selected.forEach((target, i) => {
    const button = add($("file-list"), "button", target.name, "chip");
    button.type = "button";
    button.addEventListener("click", () => showPreview(i));
  });
  $("preview-box").hidden = false;
  showPreview(0);
  updateMore();
  $("scan").disabled = false;
  setStatus(`Ready. Click Start scan.${note}`, skipped.length > 0);
}
async function request(url, options) {
  let res;
  try {
    res = await fetch(url, { cache: "no-store", ...options });
  } catch {
    throw new Error("Can't reach the server. Check that it is running.");
  }
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = Array.isArray(body.detail)
      ? body.detail.map((d) => d.msg).join("; ")
      : body.detail;
    throw new Error(detail || `Server error ${res.status}`);
  }
  return body;
}

async function submitJob(target, version, settings) {
  const form = new FormData();
  form.append("file", target.file);
  if (version) form.append("solc_version", version);
  for (const [k, v] of Object.entries(settings)) form.append(k, v);
  return (await request(`${API}/analyze/source`, { method: "POST", body: form })).job_id;
}

const isFinished = (job) => job.status !== "queued" && job.status !== "running";
// ---------- rendering ----------

// What each SWC ID in this report stands for
function showSwc(parent, entries) {
  if (!entries.length) return;
  const panel = add(parent, "details", "", "swc");
  panel.open = true; // shown straight away; click the summary to collapse it
  add(panel, "summary", `SWC IDs: ${entries.map((entry) => entry.id).join(", ")}`);
  const list = add(panel, "dl");
  for (const entry of entries) {
    add(list, "dt", entry.title ? `SWC-${entry.id} · ${entry.title}` : `SWC-${entry.id}`);
    const detail = add(list, "dd", "");
    add(detail, "div", entry.meaning || "No description stored for this ID.");
  }
}

// The SWC explanations, then Mythril's output exactly as it printed it
function showResult(view, job) {
  view.body.replaceChildren();
  showSwc(view.body, job.result.swc || []);
  add(view.body, "pre", job.result.raw_output, "output");
}

// A collapsible result section for one file
function createView(target) {
  const box = add($("results"), "details", "", "file-result");
  box.open = true;
  const title = add(box, "summary");
  add(title, "strong", target.name);
  const state = add(title, "span", "Waiting");
  const note = add(box, "p", "", "status");
  const logs = add(box, "details", "", "logs"); // Mythril's log messages
  logs.open = true;
  logs.hidden = true;
  add(logs, "summary", "Mythril logs");
  const log = add(logs, "pre");
  const body = add(box, "div");
  return {
    body,
    // An empty list hides the panel; new lines keep it scrolled to the end,
    // unless you have scrolled up to read earlier ones
    progress(lines = []) {
      const atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 20;
      logs.hidden = !lines.length;
      log.textContent = lines.join("\n");
      if (atEnd) log.scrollTop = log.scrollHeight;
    },
    set(label, text = "", isError = false) {
      state.textContent = label;
      note.textContent = text;
      note.classList.toggle("error", isError);
    },
  };
}
// ---------- scanning ----------

function finishFile(item, job) {
  showResult(item.view, job);
  item.view.progress(job.progress);
  item.view.set("Done");
  item.done = true;
}

function failFile(item, message) {
  item.view.set("Scan failed", message, true);
  item.done = true;
  item.failed = true;
}

// Check this file's job once and update its section
// (only a scan the server could not finish, e.g. a time-out, has no Mythril output)
async function updateFile(item) {
  const job = await request(`${API}/jobs/${item.jobId}`);
  if (isFinished(job)) {
    if (job.status !== "completed") {
      item.view.progress(job.progress); // shows how far Mythril got
      return failFile(item, job.error || "The scan did not finish.");
    }
    cache.set(item.key, job);
    return finishFile(item, job);
  }
  if (job.status === "running") {
    item.view.set("Scanning…");
    item.view.progress(job.progress);
  }
}

async function scan() {
  if (!selected.length || busy) return;
  const version = $("version").value;
  const started = performance.now();
  const seconds = () => Math.round((performance.now() - started) / 1000);

  busy = true;
  for (const id of ["scan", "file", "version"]) $(id).disabled = true;
  $("scan").textContent = "Scanning…";
  clearResult();

  const items = selected.map((target) => ({
    target,
    key: `${version}\n${target.text}`,
    view: createView(target),
  }));
  const doneCount = () => items.filter((i) => i.done).length;
  const tick = () => setStatus(`Scanning… ${doneCount()} of ${items.length} files finished, ${seconds()} s`);
  tick();
  const ticker = setInterval(tick, 1000);

  try {
    for (const item of items) {
      if (cache.has(item.key)) finishFile(item, cache.get(item.key));
    }
    for (const item of items.filter((i) => !i.done)) {
      try {
        item.jobId = await submitJob(item.target, version, FULL);
      } catch (err) {
        failFile(item, err.message); // this file only; the others continue
      }
    }
    while (items.some((i) => !i.done)) {
      for (const item of items.filter((i) => !i.done)) {
        try {
          await updateFile(item);
        } catch (err) {
          failFile(item, err.message);
        }
      }
      if (items.some((i) => !i.done)) await new Promise((r) => setTimeout(r, 2000));
    }
    setStatus("");
  } finally {
    clearInterval(ticker);
    busy = false;
    for (const id of ["scan", "file", "version"]) $(id).disabled = false;
    $("scan").textContent = "Start scan";
  }
}
$("file").addEventListener("change", (e) => {
  takeFiles(e.target.files);
  e.target.value = ""; // lets the same file be chosen again after editing it
});

// Stop the browser from opening a file dropped outside the box
for (const name of ["dragover", "drop"]) {
  window.addEventListener(name, (e) => e.preventDefault());
}
$("drop").addEventListener("dragover", () => $("drop").classList.add("over"));
$("drop").addEventListener("dragleave", () => $("drop").classList.remove("over"));
$("drop").addEventListener("drop", (e) => {
  $("drop").classList.remove("over");
  takeFiles(e.dataTransfer.files);
});

$("scan").addEventListener("click", scan);
