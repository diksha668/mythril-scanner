"""In-process job queue: bounded queue, fixed worker pool, TTL cleanup (stdlib only)."""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import tempfile
import time
import uuid
from collections import deque
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Deque, Dict, List, Optional

from .config import Settings
from .runner import AnalysisOptions, build_command, parse_mythril_output, run_process

log = logging.getLogger("mythril_api.jobs")


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"  # Mythril ran and returned a report (may contain issues)
    FAILED = "failed"        # compile error, timeout, crash, ...
    CANCELLED = "cancelled"


ACTIVE = {JobStatus.QUEUED, JobStatus.RUNNING}


class QueueFullError(Exception):
    pass


@dataclass
class Job:
    id: str
    kind: str
    options: AnalysisOptions
    command: List[str]
    workdir: str
    status: JobStatus = JobStatus.QUEUED
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    cancel_requested: bool = False
    done: asyncio.Event = field(default_factory=asyncio.Event)
    # Mythril's latest progress messages, shown while the scan runs
    progress: Deque[str] = field(default_factory=lambda: deque(maxlen=6))
    _task: Optional[asyncio.Task] = None

    @property
    def finished(self) -> bool:
        return self.status not in ACTIVE

    def to_dict(self, include_result: bool = True) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "job_id": self.id,
            "status": self.status.value,
            "input_type": self.kind,
            "options": self.options.public_dict(),
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "error": self.error,
            "progress": list(self.progress),
        }
        if include_result and self.result is not None:
            d["result"] = self.result
        return d


class JobManager:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._jobs: Dict[str, Job] = {}
        self._queue: Optional[asyncio.Queue] = None
        self._tasks: List[asyncio.Task] = []
        self._stopping = False
        self.mythril_version: Optional[str] = None

    # ---- lifecycle -------------------------------------------------------
    async def start(self) -> None:
        os.makedirs(self.settings.work_dir, mode=0o700, exist_ok=True)
        self._queue = asyncio.Queue(maxsize=self.settings.max_queue_size)
        for _ in range(max(1, self.settings.max_concurrent_jobs)):
            self._tasks.append(asyncio.create_task(self._worker()))
        self._tasks.append(asyncio.create_task(self._janitor()))

    async def stop(self) -> None:
        self._stopping = True
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        for job in self._jobs.values():
            self._cleanup(job)

    # ---- public API ------------------------------------------------------
    def submit(self, kind: str, payload: bytes, options: AnalysisOptions,
               bin_runtime: bool = False) -> Job:
        assert self._queue is not None, "JobManager.start() not called"
        if self._queue.full():
            raise QueueFullError()

        job_id = uuid.uuid4().hex
        workdir = tempfile.mkdtemp(prefix=f"job-{job_id[:8]}-", dir=self.settings.work_dir)
        try:
            # Fixed server-side filenames: the client's filename is never used on disk.
            name = "contract.sol" if kind == "source" else "bytecode.hex"
            input_path = os.path.join(workdir, name)
            fd = os.open(input_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(payload)
            # Mythril runs inside workdir on the bare file name, so its output never
            # contains a server path (e.g. "In file: contract.sol:12").
            command = build_command(self.settings.myth_bin, kind, name,
                                    self._mythril_options(options), bin_runtime)
            job = Job(id=job_id, kind=kind, options=options, command=command, workdir=workdir)
            self._queue.put_nowait(job_id)
        except asyncio.QueueFull:
            shutil.rmtree(workdir, ignore_errors=True)
            raise QueueFullError()
        except Exception:
            shutil.rmtree(workdir, ignore_errors=True)
            raise
        self._jobs[job_id] = job
        return job

    def get(self, job_id: str) -> Optional[Job]:
        return self._jobs.get(job_id)

    def cancel(self, job_id: str) -> Optional[Job]:
        job = self._jobs.get(job_id)
        if job is None or job.finished:
            return job
        job.cancel_requested = True
        if job.status == JobStatus.QUEUED:
            self._finish(job, JobStatus.CANCELLED, "Cancelled by request.")
        elif job._task is not None:
            job._task.cancel()  # run_process kills the whole process group
        return job

    def forget(self, job_id: str) -> bool:
        job = self._jobs.get(job_id)
        if job is None or not job.finished:
            return False
        del self._jobs[job_id]
        return True

    def stats(self) -> Dict[str, int]:
        counts = {s.value: 0 for s in JobStatus}
        for j in self._jobs.values():
            counts[j.status.value] += 1
        counts["queue_capacity"] = self.settings.max_queue_size
        counts["workers"] = self.settings.max_concurrent_jobs
        return counts

    # ---- internals -------------------------------------------------------
    def _mythril_options(self, options: AnalysisOptions) -> AnalysisOptions:
        """execution_timeout is the limit for the whole scan, so Mythril gets less of it.

        Mythril keeps working after its own timeout to write the report. The part held back
        (a fifth of the limit, at most report_margin) lets it print before it is killed.
        """
        limit = options.execution_timeout
        if not limit:
            return options
        margin = min(self.settings.report_margin, limit // 5)
        return replace(options, execution_timeout=limit - margin)

    def _cleanup(self, job: Job) -> None:
        shutil.rmtree(job.workdir, ignore_errors=True)

    def _finish(self, job: Job, status: JobStatus, error: Optional[str] = None) -> None:
        job.status = status
        job.error = error
        job.finished_at = time.time()
        job._task = None
        self._cleanup(job)
        job.done.set()

    async def _worker(self) -> None:
        assert self._queue is not None
        while True:
            job_id = await self._queue.get()
            try:
                job = self._jobs.get(job_id)
                if job is not None and job.status == JobStatus.QUEUED:
                    await self._run(job)
            finally:
                self._queue.task_done()

    async def _run(self, job: Job) -> None:
        opts = job.options
        hard_timeout = opts.execution_timeout or None  # 0: no limit
        job.status = JobStatus.RUNNING
        job.started_at = time.time()

        def note(message: str) -> None:
            elapsed = int(time.time() - job.started_at)
            job.progress.append(f"{elapsed}s  {message[:160]}")

        job._task = asyncio.create_task(
            run_process(job.command, job.workdir, hard_timeout, note))
        try:
            proc_result = await job._task
        except asyncio.CancelledError:
            # Either the client cancelled this job, or the worker itself is being
            # cancelled (shutdown). Never swallow the latter.
            current = asyncio.current_task()
            worker_cancelled = self._stopping or (
                hasattr(current, "cancelling") and current.cancelling() > 0)
            if job.cancel_requested and not worker_cancelled:
                self._finish(job, JobStatus.CANCELLED, "Cancelled by request.")
                return
            self._finish(job, JobStatus.FAILED if not job.cancel_requested else JobStatus.CANCELLED,
                         "Service shut down during analysis." if not job.cancel_requested
                         else "Cancelled by request.")
            raise
        except FileNotFoundError:
            log.error("Mythril binary not found: %s", self.settings.myth_bin)
            self._finish(job, JobStatus.FAILED, "Mythril is not installed on the server.")
            return
        except Exception:
            log.exception("Job %s crashed", job.id)
            self._finish(job, JobStatus.FAILED, "Internal error while running the analysis.")
            return

        result = parse_mythril_output(proc_result, job.workdir)
        job.result = result
        self._finish(
            job,
            JobStatus.COMPLETED if result["success"] else JobStatus.FAILED,
            result.get("error"),
        )

    async def _janitor(self) -> None:
        while True:
            await asyncio.sleep(60)
            cutoff = time.time() - self.settings.job_ttl_seconds
            stale = [j.id for j in self._jobs.values()
                     if j.finished and (j.finished_at or 0) < cutoff]
            for job_id in stale:
                self._jobs.pop(job_id, None)
