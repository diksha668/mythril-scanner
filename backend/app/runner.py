"""Build the Mythril command line, run it safely, and return its raw text output.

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
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

SOLC_VERSION_RE = re.compile(r"^\d{1,2}\.\d{1,2}\.\d{1,3}$")
CONTRACT_NAME_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]{0,127}$")
MODULE_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
HEX_RE = re.compile(r"^(0x)?(?:[0-9a-fA-F]{2})+$")
SWC_LINE_RE = re.compile(r"^SWC ID: *(\d+)\s*$", re.MULTILINE)
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")  # terminal colour codes
# Mythril's log format: "name [LEVEL]: message"
LOG_LINE_RE = re.compile(r"^[\w.\-]+ \[(DEBUG|INFO|WARNING|ERROR|CRITICAL)\]: ?(.*)", re.DOTALL)

# Title and SWC Registry description (MIT licence) for the SWC IDs Mythril can report.
SWC_INFO = json.loads(Path(__file__).with_name("swc.json").read_text(encoding="utf-8"))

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
    cmd = [myth_bin, "-v", "4", "analyze"]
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
        "-o", "text",  # Mythril's own text report, shown to the user unchanged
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


class _LogReader:
    """Sort Mythril's stderr into progress messages and error text.

    Progress (DEBUG / INFO records) goes to on_progress as it arrives. Errors, tracebacks
    and anything that is not a log record are kept, because they are part of the output.
    """

    def __init__(self, on_progress: Optional[Callable[[str], None]]):
        self.on_progress = on_progress
        self.kept: List[str] = []
        self._skipping = False  # inside a log record that is not part of the output

    def add(self, line: str) -> None:
        line = ANSI_RE.sub("", line)  # on Windows, Mythril colours its logs even into a pipe
        record = LOG_LINE_RE.match(line)
        if record:
            level = record.group(1)
            self._skipping = level in ("DEBUG", "INFO", "WARNING")
            if level in ("DEBUG", "INFO") and self.on_progress:
                self.on_progress(record.group(2).strip())
        elif line.startswith("Traceback"):
            self._skipping = False
        if not self._skipping:
            self.kept.append(line)

    async def read(self, stream: asyncio.StreamReader) -> None:
        pending = b""
        while True:
            chunk = await stream.read(65536)
            *lines, pending = (pending + chunk).split(b"\n")
            for line in lines:
                self.add(line.decode("utf-8", "replace") + "\n")
            if not chunk:
                break
        if pending:
            self.add(pending.decode("utf-8", "replace"))


async def run_process(cmd: List[str], cwd: str, hard_timeout: Optional[float],
                      on_progress: Optional[Callable[[str], None]] = None) -> ProcessResult:
    """Run without a shell, in its own process group, killed hard on timeout/cancel.

    The output is Mythril's errors (stderr) followed by its report (stdout). Its progress
    logs are not part of the output; they are passed to on_progress while it runs.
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
    logs = _LogReader(on_progress)

    async def communicate() -> bytes:
        out, _ = await asyncio.gather(proc.stdout.read(), logs.read(proc.stderr))
        await proc.wait()
        return out

    try:
        out = await asyncio.wait_for(communicate(), timeout=hard_timeout)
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
        "".join(logs.kept) + out.decode("utf-8", "replace"),
        "",  # merged into stdout
        False,
        loop.time() - start,
    )


def _scrub(text: str, workdir: Optional[str]) -> str:
    """Don't leak server paths back to clients (Mythril is run on a relative path,
    so normally there is nothing to remove)."""
    if workdir:
        text = text.replace(workdir.rstrip("/") + "/", "").replace(workdir, "")
    return text


def explain_swc_ids(output: str) -> List[Dict[str, str]]:
    """One entry for each SWC ID in Mythril's report, in the order they first appear.

    An ID that swc.json does not know is still listed, with only its registry link.
    """
    return [
        {"id": swc, "link": f"https://swcregistry.io/docs/SWC-{swc}/", **SWC_INFO.get(swc, {})}
        for swc in dict.fromkeys(SWC_LINE_RE.findall(output))
    ]


def parse_mythril_output(result: ProcessResult, workdir: Optional[str] = None) -> Dict[str, Any]:
    """Return Mythril's output exactly as it printed it.

    Whatever Mythril prints, issues, "no issues" or a compiler error, is its result.
    Only a run that the server had to stop has no result.
    The explanations of its SWC IDs go in a separate "swc" list.
    """
    if result.timed_out:
        return {
            "success": False,
            "error": "Analysis exceeded the hard time limit and was stopped.",
            "raw_output": "",
            "swc": [],
            "mythril_exit_code": result.returncode,
            "duration_seconds": round(result.duration_s, 2),
        }
    output = _scrub(result.stdout, workdir)
    return {
        "success": True,
        "error": None,
        "raw_output": output,
        "swc": explain_swc_ids(output),
        "mythril_exit_code": result.returncode,
        "duration_seconds": round(result.duration_s, 2),
    }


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
