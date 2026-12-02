// Server and file text is only ever written with textContent, never innerHTML.
"use strict";

const API = "/api/v1";
const MAX_BYTES = 512 * 1024;

// Every file gets one full scan; execution_timeout is in seconds (0 would mean no limit)
const FULL = { tx_count: 2, execution_timeout: 300 };
const HISTORY_KEY = "mythril.history";
const MAX_FILES = 100;
const $ = (id) => document.getElementById(id);

let selected = []; // [{ name, file, text }]
let busy = false;
const cache = new Map(); // finished full scans from this page visit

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
// ---------- scan history, used to detect fixes ----------

function history() {
  try { return JSON.parse(localStorage.getItem(HISTORY_KEY)) || []; } catch { return []; }
}

function remember(entry) {
  const list = [entry, ...history().filter((h) => h.source !== entry.source)].slice(0, MAX_FILES);
  try { localStorage.setItem(HISTORY_KEY, JSON.stringify(list)); } catch { /* storage off */ }
}

// Latest earlier scan, with findings, of a different version of a similar contract
function findBaseline(target) {
  const functions = parseFunctions(target.text);
  return history().find((h) => h.source !== target.text && h.issues.length &&
    similarity(parseFunctions(h.source), functions) >= 0.5);
}

// ---------- rendering ----------

const where = (issue) => `${issue.contract}.${issue.function}` +
  (issue.lineno ? ` (line ${issue.lineno})` : "");

function showDiff(parent, diff) {
  const pre = add(parent, "pre", "", "diff");
  for (const d of diff) {
    const kind = d.type === "+" ? "added" : d.type === "-" ? "removed" : "";
    add(pre, "span", `${d.type} ${String(d.line).padStart(4)} | ${d.text}\n`, kind);
  }
}

function showComparison(box, target, baseline, issues) {
  const { fixed, stillPresent, added } = compareIssues(baseline.issues, issues);
  add(box, "h3", "Fix check");
  add(box, "p", `Compared with your earlier scan of ${baseline.name}. ` +
    `No longer reported: ${fixed.length}. Still reported: ${stillPresent.length}. New: ${added.length}.`, "meta");

  const before = parseFunctions(baseline.source);
  const after = parseFunctions(target.text);

  // One block per function, so a diff is shown only once
  const groups = new Map();
  for (const issue of fixed) {
    const id = `${issue.contract}.${issue.function}`;
    if (!groups.has(id)) groups.set(id, []);
    groups.get(id).push(issue);
  }

  for (const [id, list] of groups) {
    const card = add(box, "div", "", "fix");
    const oldFn = findFunction(before, list[0]);
    const newFn = findFunction(after, list[0]);
    const remaining = [...stillPresent, ...added].some((i) => i.function === list[0].function);
    add(card, "h4", `${remaining ? "Partly fixed" : "Fixed"}: ${id}`);
    const ul = add(card, "ul");
    for (const issue of list) {
      add(ul, "li", `SWC-${issue.swc_id} ${issue.title} (${issue.severity})` +
        (issue.lineno ? `, was on line ${issue.lineno}: ${issue.code || ""}` : ""));
    }
    if (!newFn) {
      add(card, "p", "This function is not in the new file. It was removed or renamed.");
      continue;
    }
    if (!oldFn) continue;
    const diff = diffLines(oldFn, newFn);
    if (!diff.some((d) => d.type !== " ")) {
      add(card, "p", "The code inside this function did not change. The change is somewhere else, " +
        "such as a modifier, another function or the compiler version.");
      continue;
    }
    add(card, "p", `Changed lines (now lines ${newFn.start} to ${newFn.end}). ` +
      "Lines marked - are from the old file, + from the new file.", "meta");
    showDiff(card, diff);
    const guards = addedGuards(diff);
    if (guards.length) {
      add(card, "p", "Revert protection added (read from the source code):", "label");
      const items = add(card, "ul");
      for (const g of guards) add(items, "li", `Line ${g.line}: ${g.key}`);
    }
  }

  for (const [label, list] of [["Still reported", stillPresent], ["New in this file", added]]) {
    if (!list.length) continue;
    add(box, "h4", label);
    const ul = add(box, "ul");
    for (const i of list) add(ul, "li", `SWC-${i.swc_id} ${i.title} (${i.severity}) in ${where(i)}`);
  }
  if (fixed.length) {
    add(box, "p", "\"No longer reported\" means this scan did not find it. It does not prove the code is safe.", "meta");
  }
}

const rename = (text, name) => text.replace(/^In file: contract\.sol:/gm, () => `In file: ${name}:`);

// One block of raw Mythril output for each vulnerability
function showResult(view, target, job, baseline) {
  view.body.replaceChildren();
  const issues = job.result.issues || []; // the server sorts these High first
  if (baseline) showComparison(add(view.body, "div", "", "compare"), target, baseline, issues);
  const blocks = issues.length
    ? issues.map((i) => i.raw_text || JSON.stringify(i, null, 2))
    : [job.result.raw_text || "The analysis was completed successfully. No issues were detected."];
  for (const block of blocks) {
    add(view.body, "pre", rename(block, target.name).trim(), "output");
  }
}

// A collapsible result section for one file
function createView(target) {
  const box = add($("results"), "details", "", "file-result");
  box.open = true;
  const title = add(box, "summary");
  add(title, "strong", target.name);
  const state = add(title, "span", "Waiting");
  const note = add(box, "p", "", "status");
  const body = add(box, "div");
  return {
    body,
    set(label, text = "", isError = false) {
      state.textContent = label;
      note.textContent = text;
      note.classList.toggle("error", isError);
    },
  };
}
const countText = (n) => `${n} ${n === 1 ? "vulnerability finding" : "vulnerability findings"}`;

// Which compiler the server used, and why
function compilerText(job) {
  const { solc_version: used, solc_origin: origin } = job.options || {};
  if (!used) return "";
  const why = {
    user: "your choice",
    pragma: "picked from the file's pragma",
    syntax: "no pragma, so detected from the code style",
    default: "default, because the file gave no usable version",
  }[origin];
  return `Compiler used: ${used}${why ? ` (${why})` : ""}.`;
}

function failureText(job, version) {
  let message = job.error || (job.result && job.result.stderr_tail) || "The scan did not finish.";
  const used = compilerText(job);
  if (used) message += `\n\n${used}`;
  if (!version) message += "\nIf the file needs another version, choose it from the list and scan again.";
  return message;
}

// ---------- scanning ----------

function finishFile(item, job, saved = false) {
  const { target, view } = item;
  const issues = job.result.issues || [];
  showResult(view, target, job, item.baseline);
  view.set(`Full scan complete: ${countText(issues.length)}`,
    compilerText(job) + (saved ? " Saved result from the earlier scan of this exact file." : "") +
    (issues.length ? "" : " No vulnerabilities were found. This does not prove the contract is safe."));
  remember({ name: target.name, source: target.text, issues: issues.map(({ raw_text, tx_sequence, details, ...i }) => i) });
  item.done = true;
}

function failFile(item, message) {
  item.view.set("Scan failed", message, true);
  item.done = true;
  item.failed = true;
}

// Check this file's job once and update its section
async function updateFile(item, version) {
  const job = await request(`${API}/jobs/${item.jobId}`);
  if (isFinished(job)) {
    if (job.status !== "completed") return failFile(item, failureText(job, version));
    cache.set(item.key, job);
    return finishFile(item, job);
  }
  if (job.status === "running") item.view.set("Scanning…", `Running the full scan (time limit ${FULL.execution_timeout} s).`);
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

  // Baselines are chosen first, so files in this batch aren't compared with each other
  const items = selected.map((target) => ({
    target,
    key: `${version}\n${target.text}`,
    baseline: findBaseline(target),
    view: createView(target),
  }));
  const doneCount = () => items.filter((i) => i.done).length;
  const tick = () => setStatus(`Scanning… ${doneCount()} of ${items.length} files finished, ${seconds()} s`);
  tick();
  const ticker = setInterval(tick, 1000);

  try {
    for (const item of items) {
      if (cache.has(item.key)) finishFile(item, cache.get(item.key), true);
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
          await updateFile(item, version);
        } catch (err) {
          failFile(item, err.message);
        }
      }
      if (items.some((i) => !i.done)) await new Promise((r) => setTimeout(r, 2000));
    }
    const failed = items.filter((i) => i.failed).length;
    setStatus(`Finished ${items.length} ${items.length === 1 ? "file" : "files"} in ${seconds()} s` +
      (failed ? `, ${failed} with errors. See below.` : "."), failed > 0);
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
