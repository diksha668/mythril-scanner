"""Build the Mythril command line, run it safely, and normalise its JSON output.

Stdlib only, so it can be tested without the web framework installed.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import subprocess
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

SOLC_VERSION_RE = re.compile(r"^\d{1,2}\.\d{1,2}\.\d{1,3}$")
CONTRACT_NAME_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]{0,127}$")
MODULE_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
HEX_RE = re.compile(r"^(0x)?(?:[0-9a-fA-F]{2})+$")

SEVERITY_ORDER = {"High": 0, "Medium": 1, "Low": 2}
STDERR_TAIL_CHARS = 4000
# Passed to Mythril when execution_timeout is 0 (no limit). A literal 0 can't be used:
# Mythril's solver would see no time remaining, and create-timeout 0 skips contract creation.
NO_LIMIT_SECONDS = 10**9


@dataclass
class AnalysisOptions:
    tx_count: int = 2
    execution_timeout: int = 300 # 0 means no time limit
    solver_timeout_ms: int = 10_000
    create_timeout: int = 30
    solc_version: Optional[str] = None
    solc_origin: Optional[str] = None  # "user", "pragma" or "default"
    contract_name: Optional[str] = None
    modules: List[str] = field(default_factory=list)
    max_depth: Optional[int] = None

    def validate(self) -> None:
        """Defence in depth: the API validates too, but never trust callers here."""
        if self.solc_version and not SOLC_VERSION_RE.match(self.solc_version):
            raise ValueError("solc_version must look like 0.8.20")
        if self.contract_name and not CONTRACT_NAME_RE.match(self.contract_name):
            raise ValueError("contract_name must be a Solidity identifier")
        for m in self.modules:
            if not MODULE_NAME_RE.match(m):
                raise ValueError(f"invalid module name: {m!r}")
        for name in ("tx_count", "solver_timeout_ms", "create_timeout"):
            if int(getattr(self, name)) < 1:
                raise ValueError(f"{name} must be positive")
        if int(self.execution_timeout) < 0:
            raise ValueError("execution_timeout must be 0 (no limit) or positive")

    def public_dict(self) -> Dict[str, Any]:
        return {
            "tx_count": self.tx_count,
            "execution_timeout": self.execution_timeout,
            "solc_version": self.solc_version,
            "solc_origin": self.solc_origin,
            "contract_name": self.contract_name,
            "modules": self.modules or None,
            "max_depth": self.max_depth,
        }


def build_command(
    myth_bin: str,
    kind: str,
    input_path: str,
    opts: AnalysisOptions,
    bin_runtime: bool = False,
) -> List[str]:
    """Return an argv list (never a shell string) for `myth analyze`."""
    opts.validate()
    cmd = [myth_bin, "analyze"]
    if kind == "source":
        target = input_path
        if opts.contract_name:
            target = f"{input_path}:{opts.contract_name}"
        cmd.append(target)
        if opts.solc_version:
            cmd += ["--solv", opts.solc_version]
    elif kind == "bytecode":
        cmd += ["-f", input_path]
        if bin_runtime:
            cmd.append("--bin-runtime")
    else:
        raise ValueError(f"unknown input kind: {kind!r}")

    unlimited = int(opts.execution_timeout) == 0
    execution_timeout = NO_LIMIT_SECONDS if unlimited else int(opts.execution_timeout)
    create_timeout = NO_LIMIT_SECONDS if unlimited else int(opts.create_timeout)
    cmd += [
        "-o", "json",
        "-t", str(int(opts.tx_count)),
        "--execution-timeout", str(execution_timeout),
        "--solver-timeout", str(int(opts.solver_timeout_ms)),
        "--create-timeout", str(create_timeout),
    ]
    if opts.modules:
        cmd += ["-m", ",".join(opts.modules)]
    if opts.max_depth:
        cmd += ["--max-depth", str(int(opts.max_depth))]
    return cmd


@dataclass
class ProcessResult:
    returncode: Optional[int]
    stdout: str
    stderr: str
    timed_out: bool
    duration_s: float


def _kill_group(proc: asyncio.subprocess.Process) -> None:
    if os.name == "nt":
        # Windows has no process groups to signal: taskkill /T ends solc/z3 children too.
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass


async def run_process(cmd: List[str], cwd: str, hard_timeout: Optional[float]) -> ProcessResult:
    """Run without a shell, in its own process group, killed hard on timeout/cancel.

    A hard_timeout of None waits until the process ends.
    """
    loop = asyncio.get_running_loop()
    start = loop.time()
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=cwd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,  # own process group -> we can kill solc/z3 children too
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=hard_timeout)
    except asyncio.TimeoutError:
        _kill_group(proc)
        await proc.wait()
        return ProcessResult(proc.returncode, "", "", True, loop.time() - start)
    except asyncio.CancelledError:
        _kill_group(proc)
        await proc.wait()
        raise
    return ProcessResult(
        proc.returncode,
        out.decode("utf-8", "replace"),
        err.decode("utf-8", "replace"),
        False,
        loop.time() - start,
    )


def _extract_json(stdout: str) -> Any:
    text = stdout.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # Tolerate stray log lines before/after the JSON object.
    i, j = text.find("{"), text.rfind("}")
    if i != -1 and j > i:
        try:
            return json.loads(text[i : j + 1])
        except json.JSONDecodeError:
            return None
    return None


def normalize_issue(raw: Dict[str, Any]) -> Dict[str, Any]:
    swc = raw.get("swc-id") or raw.get("swcID") or raw.get("swc_id")
    swc = str(swc).replace("SWC-", "") if swc not in (None, "") else None
    description = raw.get("description") or ""
    head, _, tail = description.partition("\n")
    return {
        "title": raw.get("title"),
        "swc_id": swc,
        "swc_url": f"https://swcregistry.io/docs/SWC-{swc}" if swc else None,
        "severity": raw.get("severity"),
        "contract": raw.get("contract"),
        "function": raw.get("function"),
        "address": raw.get("address"),
        "filename": os.path.basename(raw["filename"]) if raw.get("filename") else None,
        "lineno": raw.get("lineno"),
        "code": raw.get("code"),
        "description": head.strip(),
        "details": tail.strip() or None,
        "gas": {"min": raw.get("min_gas_used"), "max": raw.get("max_gas_used")},
        "tx_sequence": raw.get("tx_sequence"),
    }


def summarize(issues: List[Dict[str, Any]]) -> Dict[str, int]:
    counts = {"total": len(issues), "high": 0, "medium": 0, "low": 0}
    for issue in issues:
        key = str(issue.get("severity") or "").lower()
        if key in counts:
            counts[key] += 1
    return counts


def _sort_key(issue: Dict[str, Any]):
    return (
        SEVERITY_ORDER.get(issue.get("severity") or "", 9),
        issue.get("lineno") if isinstance(issue.get("lineno"), int) else 10**9,
        issue.get("address") if isinstance(issue.get("address"), int) else 10**9,
    )


def _scrub(text: str, workdir: Optional[str]) -> str:
    """Don't leak server paths back to clients."""
    if workdir:
        text = text.replace(workdir.rstrip("/") + "/", "").replace(workdir, "")
    return text


def render_raw_text(issues: List[Dict[str, Any]], workdir: Optional[str] = None) -> Optional[str]:
    """Render the JSON issues with Mythril's own template, like `myth analyze` text output."""
    try:
        from jinja2 import Environment, PackageLoader

        env = Environment(loader=PackageLoader("mythril.analysis"), trim_blocks=True)
        # Show bare file names, not server paths.
        shown = [
            {**i, "filename": os.path.basename(i["filename"])} if i.get("filename") else i
            for i in issues
        ]
        text = env.get_template("report_as_text.jinja2").render(issues=shown)
    except Exception:  # Mythril not importable here, or an unexpected issue shape
        return None
    return _scrub(text, workdir)


def parse_mythril_output(result: ProcessResult, workdir: Optional[str] = None) -> Dict[str, Any]:
    base: Dict[str, Any] = {
        "success": False,
        "error": None,
        "issues": [],
        "summary": summarize([]),
        "mythril_exit_code": result.returncode,
        "duration_seconds": round(result.duration_s, 2),
    }
    if result.timed_out:
        base["error"] = "Analysis exceeded the hard time limit and was stopped."
        return base

    data = _extract_json(result.stdout)
    if not isinstance(data, dict) or "issues" not in data:
        base["error"] = "Mythril did not return a JSON report."
        tail = _scrub(result.stderr[-STDERR_TAIL_CHARS:], workdir).strip()
        if tail:
            base["stderr_tail"] = tail
        return base

    raw_issues = [i for i in (data.get("issues") or []) if isinstance(i, dict)]
    # Each issue also carries its own block of raw Mythril text
    issues = [
        {**normalize_issue(i), "raw_text": render_raw_text([i], workdir)} for i in raw_issues
    ]
    issues.sort(key=_sort_key)
    error = data.get("error")
    base.update(
        raw_text=None if error else render_raw_text(raw_issues, workdir),
    )
    base.update(
        success=bool(data.get("success", error is None)) and not error,
        error=_scrub(str(error), workdir) if error else None,
        issues=issues,
        summary=summarize(issues),
    )
    return base


async def mythril_version(myth_bin: str, timeout: float = 60) -> Optional[str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            myth_bin, "version",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        text = out.decode("utf-8", "replace").strip().splitlines()
        return text[-1] if text else None
    except (FileNotFoundError, PermissionError, asyncio.TimeoutError):
        return None
