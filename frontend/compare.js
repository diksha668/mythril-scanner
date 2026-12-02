// Source parsing and "what got fixed" comparison between two scans. No DOM code here.
"use strict";

// Blank out comments and strings but keep every position and newline
function maskSource(source) {
  return source.replace(
    /\/\/[^\n]*|\/\*[\s\S]*?\*\/|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'/g,
    (m) => m.replace(/[^\n]/g, " "),
  );
}

// Index just past the brace that closes the one at `open`
function blockEnd(code, open) {
  let depth = 0;
  for (let i = open; i < code.length; i++) {
    if (code[i] === "{") depth++;
    else if (code[i] === "}" && --depth === 0) return i + 1;
  }
  return code.length;
}

// Every function that has a body, with its contract and 1-based line range
function parseFunctions(source) {
  const text = source.replace(/\r/g, "");
  const code = maskSource(text);
  const lines = text.split("\n");
  const lineAt = (i) => code.slice(0, i).split("\n").length;
  const contracts = [...code.matchAll(/\b(?:contract|library)\s+([A-Za-z_$][\w$]*)[^{;]*\{/g)]
    .map((m) => ({ name: m[1], start: m.index, end: blockEnd(code, m.index + m[0].length - 1) }));

  const found = [];
  const header = /\bfunction\b\s*([A-Za-z_$][\w$]*)?\s*\(|\b(constructor|fallback|receive)\s*\(/g;
  for (const m of code.matchAll(header)) {
    // The body starts at the first "{". A ";" first means there is no body.
    const rest = code.slice(m.index);
    const open = rest.search(/[{;]/);
    if (open < 0 || rest[open] === ";") continue;
    const contract = contracts.find((c) => m.index > c.start && m.index < c.end);
    const start = lineAt(m.index);
    const end = lineAt(blockEnd(code, m.index + open) - 1);
    found.push({
      name: m[1] || m[2] || "fallback",
      contract: contract ? contract.name : "",
      start,
      end,
      lines: lines.slice(start - 1, end),
    });
  }
  return found;
}

const shortName = (signature) => String(signature || "").split("(")[0];

function findFunction(functions, issue) {
  const same = functions.filter((f) => f.name === shortName(issue.function));
  return same.find((f) => f.contract === issue.contract) || same[0] || null;
}

// Share of function names two files have in common (0 to 1)
function similarity(a, b) {
  const x = new Set(a.map((f) => f.name));
  const y = new Set(b.map((f) => f.name));
  const shared = [...x].filter((n) => y.has(n)).length;
  return shared / (new Set([...x, ...y]).size || 1);
}

// Pair old and new findings: same type and function, preferring the same line of code
function compareIssues(before, after) {
  const key = (i) => `${i.swc_id}|${i.title}|${i.function}`;
  const left = [...after];
  const stillPresent = [];
  let unmatched = [...before];
  for (const sameCode of [true, false]) {
    unmatched = unmatched.filter((old) => {
      const at = left.findIndex((n) => key(n) === key(old) && (!sameCode || n.code === old.code));
      if (at < 0) return true;
      stillPresent.push(left.splice(at, 1)[0]);
      return false;
    });
  }
  return { fixed: unmatched, stillPresent, added: left };
}

// Line diff (longest common subsequence), ignoring indentation and blank lines
function diffLines(oldFn, newFn) {
  const rows = (fn) => fn.lines
    .map((text, i) => ({ text, key: text.trim(), line: fn.start + i }))
    .filter((r) => r.key);
  const a = rows(oldFn);
  const b = rows(newFn);
  const size = Array.from({ length: a.length + 1 }, () => new Array(b.length + 1).fill(0));
  for (let i = a.length - 1; i >= 0; i--) {
    for (let j = b.length - 1; j >= 0; j--) {
      size[i][j] = a[i].key === b[j].key
        ? size[i + 1][j + 1] + 1
        : Math.max(size[i + 1][j], size[i][j + 1]);
    }
  }
  const out = [];
  let i = 0;
  let j = 0;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i].key === b[j].key) {
      out.push({ type: " ", ...b[j] });
      i++; j++;
    } else if (i < a.length && (j >= b.length || size[i + 1][j] >= size[i][j + 1])) {
      out.push({ type: "-", ...a[i++] });
    } else {
      out.push({ type: "+", ...b[j++] });
    }
  }
  return out;
}

// Added lines that can make a transaction revert
const addedGuards = (diff) => diff.filter((d) => d.type === "+" &&
  /\b(require|revert|assert)\b|\bnonReentrant\b|\bonly[A-Z]\w*/.test(maskSource(d.text)));

if (typeof module !== "undefined") {
  module.exports = { parseFunctions, findFunction, similarity, compareIssues, diffLines, addedGuards };
}
