"""Service settings, read from environment variables (stdlib only)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from typing import List, Optional


def _int(name: str, default: int) -> int:
    value = os.getenv(name)
    return int(value) if value not in (None, "") else default


def _list(name: str) -> List[str]:
    value = os.getenv(name, "")
    return [v.strip() for v in value.split(",") if v.strip()]


@dataclass(frozen=True)
class Settings:
    # Path or name of the Mythril CLI.
    myth_bin: str = "myth"
    # Where per-job temp directories are created.
    work_dir: str = "/tmp/mythril-jobs"

    # Compiler used when none is chosen and the pragma gives no usable version.
    default_solc_version: str = "0.8.20"

    # Upload / input limits.
    max_upload_bytes: int = 512 * 1024

    # Concurrency. Mythril is CPU- and RAM-heavy (Z3); keep this low.
    max_concurrent_jobs: int = 2
    max_queue_size: int = 200  # must hold a full batch from the web page (200 files)

    # Analysis defaults and ceilings (clients may ask for less, never more).
    default_tx_count: int = 2
    max_tx_count: int = 4
    default_execution_timeout: int = 300
    max_execution_timeout: int = 900
    solver_timeout_ms: int = 100_000  # per solver query; higher misses fewer findings
    create_timeout: int = 30
    # Extra seconds on top of Mythril's own timeouts before the process is killed.
    hard_kill_grace: int = 60

    # Finished jobs are forgotten after this many seconds.
    job_ttl_seconds: int = 3600

    # If set, every /api request must send it in the X-API-Key header.
    api_key: Optional[str] = None
    cors_origins: List[str] = field(default_factory=list)


def load_settings(**overrides) -> Settings:
    s = Settings(
        myth_bin=os.getenv("MYTH_BIN", "myth"),
        work_dir=os.getenv("WORK_DIR", "/tmp/mythril-jobs"),
        default_solc_version=os.getenv("DEFAULT_SOLC_VERSION") or "0.8.20",
        max_upload_bytes=_int("MAX_UPLOAD_BYTES", 512 * 1024),
        max_concurrent_jobs=_int("MAX_CONCURRENT_JOBS", 2),
        max_queue_size=_int("MAX_QUEUE_SIZE", 200),
        default_tx_count=_int("DEFAULT_TX_COUNT", 2),
        max_tx_count=_int("MAX_TX_COUNT", 4),
        default_execution_timeout=_int("DEFAULT_EXECUTION_TIMEOUT", 300),
        max_execution_timeout=_int("MAX_EXECUTION_TIMEOUT", 900),
        solver_timeout_ms=_int("SOLVER_TIMEOUT_MS", 100_000),
        create_timeout=_int("CREATE_TIMEOUT", 30),
        hard_kill_grace=_int("HARD_KILL_GRACE", 60),
        job_ttl_seconds=_int("JOB_TTL_SECONDS", 3600),
        api_key=os.getenv("API_KEY") or None,
        cors_origins=_list("CORS_ORIGINS"),
    )
    return replace(s, **overrides) if overrides else s
