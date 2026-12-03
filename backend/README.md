# Mythril Scanner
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

## Powershell command

```powershell
$env:MYTH_BIN = "C:\Diksha\mythril-develop\.venv\Scripts\myth.exe"
$env:WORK_DIR = Join-Path $env:TEMP "mythril-jobs"
$env:MAX_CONCURRENT_JOBS = "3"
& "C:\Diksha\mythril-develop\.venv\Scripts\python.exe" -m uvicorn app.main:app --app-dir "C:\Diksha\mythril scanner\backend" --host 127.0.0.1 --port 8001
```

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


## List of detected vulnerabilities:

| Detector | Description | SWC ID |
|---|---|---|
| AccidentallyKillable | Contract can be accidentally killed by anyone | SWC-106 |
| ArbitraryJump | Caller can redirect execution to arbitrary bytecode locations | SWC-127 |
| ArbitraryStorage | Caller can write to arbitrary storage locations | SWC-124 |
| ArbitraryDelegateCall | Delegatecall to a user-specified address | SWC-112 |
| EtherThief | Any sender can withdraw ETH from the contract account | SWC-105 |
| Exceptions | Assertion violation | SWC-110 |
| ExternalCalls | External call to another contract | SWC-107 |
| IntegerArithmetics | Integer overflow or underflow | SWC-101 |
| MultipleSends | Multiple external calls in the same transaction | SWC-113 |
| PredictableVariables | Control flow depends on a predictable environment variable | SWC-116 (timestamp) or SWC-120 (other block values) |
| RequirementsViolation | Requirement Violation | SWC-123 |
| StateChangeAfterCall | State change after an external call | SWC-107 |
| TransactionOrderDependence | Transaction Order Dependence | SWC-114 |
| TxOrigin | Control flow depends on tx.origin | SWC-115 |
| UncheckedRetval | Return value of an external call is not checked | SWC-104 |
| UnexpectedEther | Unexpected Ether Balance | SWC-132 |
| UserAssertions | A user-defined assertion has been triggered | SWC-110 |

[Each SWC ID is explained at `https://swcregistry.io/docs/SWC-<number>`]