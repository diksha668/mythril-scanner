# Mythril Analysis API

An HTTP backend for [Mythril](https://github.com/ConsenSysDiligence/mythril), the symbolic-execution
security analyser for EVM smart contracts. You upload a Solidity file or EVM bytecode, and Mythril
runs it as a background job. You then poll for JSON results or download a Markdown report.

```
client ──HTTP──▶ FastAPI ──▶ bounded queue ──▶ N workers ──▶ `myth analyze … -o json`
                    ▲                                          (own process group,
                    └──────── JSON / Markdown ◀── normaliser ◀── hard timeout, temp dir)
```

## Layout

| Path | Purpose |
|---|---|
| `app/main.py` | FastAPI routes, request validation, API-key auth |
| `app/jobs.py` | In-memory job store, bounded queue, worker pool, cancel, TTL cleanup |
| `app/runner.py` | Builds the `myth` argv, runs it safely, parses and normalises the JSON output |
| `app/report.py` | Markdown report renderer |
| `app/config.py` | Settings from environment variables |
| `tests/` | Stdlib tests that use a fake `myth` binary (no Mythril needed) |
| `examples/Vault.sol` | A deliberately vulnerable contract (reentrancy + unprotected selfdestruct) |

## Run

**Docker (recommended).** Mythril, solc and Z3 come from the official `mythril/myth` image.

```bash
docker compose up --build
curl http://127.0.0.1:8000/health
```

Interactive API docs are served at http://127.0.0.1:8000/docs.

**Local:**

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install mythril -r requirements.txt     # Mythril supports Python 3.8–3.11 best
uvicorn app.main:app --reload
```

## API

| Method | Path | Description |
|---|---|---|
| `GET` | `/health` | Mythril version, queue stats, limits |
| `POST` | `/api/v1/analyze/source` | multipart: `file` (.sol), optional `contract_name`, `solc_version`, `tx_count`, `execution_timeout`, `modules` (comma-separated), `max_depth` → **202** + `job_id` |
| `POST` | `/api/v1/analyze/bytecode` | JSON: `{"bytecode": "0x6080…", "bin_runtime": false, …same options}` → **202** |
| `GET` | `/api/v1/jobs/{id}?wait=30` | Job status and result. `wait` long-polls for up to 60 s |
| `GET` | `/api/v1/jobs/{id}/report.md` | Markdown report (once the job has finished) |
| `DELETE` | `/api/v1/jobs/{id}` | Cancels an active job, or deletes a finished one |

Job status values: `queued` → `running` → `completed` | `failed` | `cancelled`.
A `completed` job means Mythril produced a report, which can still contain findings.
A `failed` job means a compile error, a timeout or a crash; the reason is in `error`.

### Example

```bash
JOB=$(curl -s -F file=@examples/Vault.sol -F solc_version=0.8.20 -F tx_count=2 \
        http://127.0.0.1:8000/api/v1/analyze/source | python3 -c 'import sys,json;print(json.load(sys.stdin)["job_id"])')

curl -s "http://127.0.0.1:8000/api/v1/jobs/$JOB?wait=60" | python3 -m json.tool
curl -s "http://127.0.0.1:8000/api/v1/jobs/$JOB/report.md"
```

Result shape:

```json
{
  "job_id": "…", "status": "completed", "input_type": "source",
  "options": {"tx_count": 2, "execution_timeout": 120, "solc_version": "0.8.20", …},
  "result": {
    "success": true, "error": null, "duration_seconds": 41.7,
    "summary": {"total": 2, "high": 1, "medium": 0, "low": 1},
    "issues": [{
      "title": "Unprotected Selfdestruct", "swc_id": "106",
      "swc_url": "https://swcregistry.io/docs/SWC-106", "severity": "High",
      "contract": "Vault", "function": "kill()", "lineno": 22, "address": 500,
      "code": "selfdestruct(payable(msg.sender))",
      "description": "…", "details": "…", "gas": {"min": 50, "max": 60}, "tx_sequence": {…}
    }]
  }
}
```

Issues are sorted High → Medium → Low, then by line number.

## Configuration (environment variables)

| Variable | Default | Notes |
|---|---|---|
| `MYTH_BIN` | `myth` | Path to the Mythril CLI |
| `WORK_DIR` | `/tmp/mythril-jobs` | Per-job temp dirs; deleted when each job ends |
| `MAX_CONCURRENT_JOBS` | `2` | Each Mythril run can use several GB of RAM |
| `MAX_QUEUE_SIZE` | `200` | When full, new jobs get 503 with a `Retry-After` header |
| `DEFAULT_TX_COUNT` / `MAX_TX_COUNT` | `2` / `4` | Cost grows exponentially with transaction count |
| `DEFAULT_EXECUTION_TIMEOUT` / `MAX_EXECUTION_TIMEOUT` | `120` / `900` | Seconds. A request may send `execution_timeout=0` for no time limit (not capped by the maximum) |
| `SOLVER_TIMEOUT_MS`, `CREATE_TIMEOUT` | `100000`, `30` | Passed to Mythril. `CREATE_TIMEOUT` is ignored when there is no time limit |
| `HARD_KILL_GRACE` | `60` | Seconds beyond Mythril's own timeouts before the process group is killed |
| `MAX_UPLOAD_BYTES` | `524288` | |
| `JOB_TTL_SECONDS` | `3600` | Finished jobs are forgotten after this long |
| `API_KEY` | unset | When set, every `/api/*` call needs an `X-API-Key` header |
| `CORS_ORIGINS` | unset | Comma-separated list for a browser frontend |

## Security design

- **No shell.** Mythril is started with `create_subprocess_exec` and an argv list. Every
  user-controlled value (solc version, contract name, module names) is checked against a strict
  regex in both the API layer and the runner.
- **No user-controlled paths.** Uploads are written to `contract.sol` / `bytecode.hex` inside a
  fresh `mkdtemp` directory with mode `0600` and `O_EXCL`. The client's filename is never used on disk.
- **Import statements are rejected.** An `import` would resolve against the server filesystem,
  so the API requires a flattened file (`forge flatten`, `npx hardhat flatten`).
- **Bounded resources.** Upload size limit, a ceiling on transaction count and timeout, a bounded
  queue and a fixed worker pool. Each run is placed in its own process group, so a timeout or
  cancel kills solc and Z3 children as well. Compose sets memory, CPU and PID limits, drops all
  capabilities, sets `no-new-privileges` and runs as a non-root user.
- **No path leakage.** Server temp paths are removed from errors and stderr before they are
  returned to clients.
- **Constant-time API-key check** (`hmac.compare_digest`).

For anything public-facing, also put it behind a TLS reverse proxy with rate limiting.

## Limitations and next steps

- **Single-process, in-memory store.** Jobs are lost on restart, and uvicorn must run with
  `--workers 1`. To scale out, replace `JobManager` with Redis + RQ/Celery (or Postgres) and run
  separate worker containers. The `runner.py` module can be reused unchanged.
- **Single-file sources only** (no imports, no remappings, no `--solc-json`).
- **Compiler download.** The Docker build pre-installs a few solc versions (`SOLC_VERSIONS` build
  arg). Any other `solc_version`, or Mythril's pragma auto-detection, needs outbound network access
  from the container.
- **On-chain analysis** (`myth analyze -a <address> --rpc …`) is not exposed. It would need an
  RPC endpoint and an allow-list to avoid SSRF.

## Tests

```bash
python3 tests/test_core.py -v
```

The tests run the real runner and job queue against `tests/fake_myth.py`. They cover the success
path, Mythril-reported errors, non-JSON output, hard-timeout kill, cancellation, queue-full,
argument-injection rejection and path scrubbing. They need neither Mythril nor FastAPI.


## Powershell command
$env:MYTH_BIN = "C:\Diksha\mythril-develop\.venv\Scripts\myth.exe"
$env:WORK_DIR = Join-Path $env:TEMP "mythril-jobs"
$env:MAX_CONCURRENT_JOBS = "3"
& "C:\Diksha\mythril-develop\.venv\Scripts\python.exe" -m uvicorn app.main:app --app-dir "C:\Diksha\mythril scanner\backend" --host 127.0.0.1 --port 8001


## Mythril commands

List all Mythril commands:

```powershell
docker exec backend-mythril-api-1 myth --help
```

List every option of `myth analyze` (timeouts, transaction count, `--solv`, output format, modules):

```powershell
docker exec backend-mythril-api-1 myth analyze --help
```

List all the vulnerabilities Mythril detects (17 detectors in v0.24.8):

```powershell
docker exec backend-mythril-api-1 myth list-detectors
```

Show the installed Mythril version:

```powershell
docker exec backend-mythril-api-1 myth version
```

Add `> file.txt` to the end of a command to save its output to a file.

## Documentation

- `myth version` and `myth --help`: [Mythril installation docs](https://github.com/ConsenSysDiligence/mythril/blob/v0.24.8/docs/source/installation.rst).
- `myth list-detectors` and `myth analyze --help` are not in the docs. `myth --help` lists them, and
  they are defined in [`mythril/interfaces/cli.py`](https://github.com/ConsenSysDiligence/mythril/blob/v0.24.8/mythril/interfaces/cli.py).
- `docker exec`: [Docker documentation](https://docs.docker.com/reference/cli/docker/container/exec/).
