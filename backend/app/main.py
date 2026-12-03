"""FastAPI application exposing Mythril as an asynchronous analysis API."""
from __future__ import annotations

import asyncio
import hmac
import logging
import os
import re
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from typing import List, Optional

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from .config import load_settings
from .jobs import JobManager, QueueFullError
from .solc_pick import pick_version
from .runner import (
    CONTRACT_NAME_RE,
    HEX_RE,
    MODULE_NAME_RE,
    SOLC_VERSION_RE,
    AnalysisOptions,
    mythril_version,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("mythril_api")

settings = load_settings()
manager = JobManager(settings)

JOB_ID_RE = re.compile(r"^[0-9a-f]{32}$")
IMPORT_RE = re.compile(r"\bimport\b")  # reserved word, so it can only be a directive
# Comments and strings are matched together so that "//" inside a string is not a comment.
COMMENT_OR_STRING_RE = re.compile(
    r"//[^\r\n\v\f\x85  ]*|/\*.*?\*/|\"(?:\\.|[^\"\\\r\n])*\"|'(?:\\.|[^'\\\r\n])*'",
    re.DOTALL,
)


def has_import(source: str) -> bool:
    """True if an import appears anywhere in the code, not only at the start of a line."""
    return IMPORT_RE.search(COMMENT_OR_STRING_RE.sub(" ", source)) is not None


@asynccontextmanager
async def lifespan(_: FastAPI):
    await manager.start()
    manager.mythril_version = await mythril_version(settings.myth_bin)
    log.info("Mythril: %s", manager.mythril_version or "NOT FOUND")
    yield
    await manager.stop()


app = FastAPI(
    title="Mythril Analysis API",
    version="1.0.0",
    description="Submit Solidity source or EVM bytecode; Mythril analyses it asynchronously.",
    lifespan=lifespan,
)

if settings.cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type", "X-API-Key"],
    )


# ---- auth -----------------------------------------------------------------
async def require_api_key(x_api_key: Optional[str] = Header(default=None)) -> None:
    if settings.api_key is None:
        return
    if not x_api_key or not hmac.compare_digest(x_api_key.encode(), settings.api_key.encode()):
        raise HTTPException(status_code=401, detail="Invalid or missing API key.")


# ---- request models ---------------------------------------------------------
class OptionsIn(BaseModel):
    tx_count: Optional[int] = Field(None, ge=1, description="Transactions to explore (depth).")
    execution_timeout: Optional[int] = Field(None, ge=0, description="Seconds; 0 means no limit.")
    solc_version: Optional[str] = Field(None, pattern=SOLC_VERSION_RE.pattern, examples=["0.8.20"])
    contract_name: Optional[str] = Field(None, pattern=CONTRACT_NAME_RE.pattern)
    modules: List[str] = Field(default_factory=list, max_length=20,
                               description="Restrict to these detection modules.")
    max_depth: Optional[int] = Field(None, ge=8, le=1024)


class BytecodeIn(OptionsIn):
    bytecode: str = Field(..., min_length=2, max_length=2 * settings.max_upload_bytes + 2,
                          description="Hex-encoded EVM bytecode (0x prefix optional).")
    bin_runtime: bool = Field(False, description="True if this is runtime (deployed) bytecode.")


def make_options(o: OptionsIn) -> AnalysisOptions:
    tx = o.tx_count or settings.default_tx_count
    timeout = o.execution_timeout
    if timeout is None:
        timeout = settings.default_execution_timeout
    if 0 < timeout < 10:
        raise HTTPException(422, "execution_timeout must be 0 (no limit) or at least 10s.")
    if tx > settings.max_tx_count:
        raise HTTPException(422, f"tx_count may not exceed {settings.max_tx_count}.")
    if timeout > settings.max_execution_timeout:
        raise HTTPException(422, f"execution_timeout may not exceed {settings.max_execution_timeout}s.")
    for m in o.modules:
        if not MODULE_NAME_RE.match(m):
            raise HTTPException(422, f"Invalid module name: {m!r}")
    return AnalysisOptions(
        tx_count=tx,
        execution_timeout=timeout,
        solver_timeout_ms=settings.solver_timeout_ms,
        create_timeout=settings.create_timeout,
        solc_version=o.solc_version,
        contract_name=o.contract_name,
        modules=list(o.modules),
        max_depth=o.max_depth,
    )


def _submit(kind: str, payload: bytes, opts: AnalysisOptions, bin_runtime: bool = False):
    try:
        job = manager.submit(kind, payload, opts, bin_runtime)
    except QueueFullError:
        raise HTTPException(503, "Analysis queue is full; retry later.", headers={"Retry-After": "30"})
    return JSONResponse(
        status_code=202,
        content={
            "job_id": job.id,
            "status": job.status.value,
            "links": {
                "self": f"/api/v1/jobs/{job.id}",
                "output": f"/api/v1/jobs/{job.id}/output.txt",
            },
        },
        headers={"Location": f"/api/v1/jobs/{job.id}"},
    )


def _get_job_or_404(job_id: str):
    job = manager.get(job_id) if JOB_ID_RE.match(job_id) else None
    if job is None:
        raise HTTPException(404, "Job not found (it may have expired).")
    return job


# ---- routes -------------------------------------------------------------------
@app.get("/health", tags=["meta"])
async def health():
    return {
        "status": "ok" if manager.mythril_version else "degraded",
        "mythril": manager.mythril_version,
        "mythril_path": shutil.which(settings.myth_bin),
        "jobs": manager.stats(),
        "limits": {
            "max_upload_bytes": settings.max_upload_bytes,
            "max_tx_count": settings.max_tx_count,
            "max_execution_timeout": settings.max_execution_timeout,
        },
    }


@app.post("/api/v1/analyze/source", status_code=202, tags=["analysis"],
          dependencies=[Depends(require_api_key)])
async def analyze_source(
    file: UploadFile = File(..., description="A single, flattened .sol file."),
    contract_name: Optional[str] = Form(None),
    solc_version: Optional[str] = Form(None),
    tx_count: Optional[int] = Form(None),
    execution_timeout: Optional[int] = Form(None),
    modules: Optional[str] = Form(None, description="Comma-separated module names."),
    max_depth: Optional[int] = Form(None),
):
    try:
        opts_in = OptionsIn(
            contract_name=contract_name or None,
            solc_version=solc_version or None,
            tx_count=tx_count,
            execution_timeout=execution_timeout,
            modules=[m.strip() for m in (modules or "").split(",") if m.strip()],
            max_depth=max_depth,
        )
    except ValidationError as exc:
        raise RequestValidationError(exc.errors(include_url=False))
    opts = make_options(opts_in)

    if file.filename and not file.filename.lower().endswith(".sol"):
        raise HTTPException(415, "Upload a Solidity (.sol) file.")
    raw = await file.read(settings.max_upload_bytes + 1)
    if len(raw) > settings.max_upload_bytes:
        raise HTTPException(413, f"File exceeds {settings.max_upload_bytes} bytes.")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(422, "File must be UTF-8 text.")
    if not text.strip() or "\x00" in text:
        raise HTTPException(422, "File is empty or not a text file.")
    if has_import(text):
        # Imports would resolve against the server's filesystem; require a flattened file.
        raise HTTPException(
            422,
            "import statements are not supported. Flatten the contract first "
            "(e.g. `forge flatten` or `npx hardhat flatten`).",
        )
    # The compiler version is optional: use the user's choice, else the pragma, else the default.
    if opts.solc_version:
        opts.solc_origin = "user"
    else:
        opts.solc_version, opts.solc_origin = await asyncio.to_thread(
            pick_version, text, settings.default_solc_version
        )
    return _submit("source", raw, opts)


@app.post("/api/v1/analyze/bytecode", status_code=202, tags=["analysis"],
          dependencies=[Depends(require_api_key)])
async def analyze_bytecode(body: BytecodeIn):
    code = re.sub(r"\s+", "", body.bytecode)
    if not HEX_RE.match(code):
        raise HTTPException(422, "bytecode must be an even-length hex string.")
    if code.startswith("0x"):
        code = code[2:]
    opts = make_options(body)
    if opts.solc_version or opts.contract_name:
        raise HTTPException(422, "solc_version and contract_name apply to source uploads only.")
    return _submit("bytecode", code.encode("ascii"), opts, bin_runtime=body.bin_runtime)


@app.get("/api/v1/jobs/{job_id}", tags=["jobs"], dependencies=[Depends(require_api_key)])
async def get_job(
    job_id: str,
    wait: int = Query(0, ge=0, le=60, description="Long-poll up to N seconds for completion."),
):
    job = _get_job_or_404(job_id)
    if wait and not job.finished:
        try:
            await asyncio.wait_for(job.done.wait(), timeout=wait)
        except asyncio.TimeoutError:
            pass
    return job.to_dict()


@app.get("/api/v1/jobs/{job_id}/output.txt", tags=["jobs"], response_class=PlainTextResponse,
         dependencies=[Depends(require_api_key)])
async def get_output(job_id: str):
    """Mythril's raw text output for a finished job."""
    job = _get_job_or_404(job_id)
    if not job.finished:
        raise HTTPException(409, f"Job is still {job.status.value}.")
    if not job.result:
        raise HTTPException(404, job.error or "This job has no Mythril output.")
    return PlainTextResponse(job.result["raw_output"])


@app.delete("/api/v1/jobs/{job_id}", tags=["jobs"], dependencies=[Depends(require_api_key)])
async def delete_job(job_id: str):
    """Cancel an active job, or forget a finished one."""
    job = _get_job_or_404(job_id)
    if job.finished:
        manager.forget(job_id)
        return Response(status_code=204)
    manager.cancel(job_id)
    return JSONResponse(status_code=202, content=job.to_dict(include_result=False))


# ---- frontend -----------------------------------------------------------------
# Mounted last so the API routes above take priority.
FRONTEND_DIR = Path(os.getenv("FRONTEND_DIR") or Path(__file__).resolve().parents[2] / "frontend")
if FRONTEND_DIR.is_dir():
    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")


@app.middleware("http")
async def revalidate_files(request, call_next):
    """Make the browser check for new page files, so it never shows an old design."""
    response = await call_next(request)
    response.headers.setdefault("Cache-Control", "no-cache")
    return response
