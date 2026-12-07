# Mythril Scanner: Workflow aur Explanation

Yeh project ek web tool hai. Aap Solidity (`.sol`) smart contract upload karte ho, aur **Mythril**
(symbolic-execution security analyser) uski vulnerabilities dhoondhta hai. Result browser mein dikhta hai.

## 1. Poora flow ek nazar mein

```
 Browser (frontend)                       Server (backend, FastAPI)                 Mythril
 ──────────────────                       ─────────────────────────                 ───────
 1. .sol files choose / drag-drop
 2. Preview + "Start scan"
 3. Har file ke liye
    POST /api/v1/analyze/source  ───────▶ 4. Validate (size, .sol, UTF-8, no import)
                                          5. Compiler version chuno (user / pragma / default)
                                          6. Temp folder + contract.sol banao
                                          7. Job queue mein daalo  ──▶ 202 + job_id
 8. Har 2 sec: GET /api/v1/jobs/{id} ───▶ 9. Worker `myth analyze ...` chalata hai ─▶ solc compile
                                             (alag process, hard timeout)              + symbolic exec
                                         10. Output jaisa hai waisa rakho ◀──────────── text output
 11. status = completed ◀──────────────── 12. Job result store, temp folder delete
 12. Mythril ka raw output dikhao (bina kisi badlav ke)
```

**Folder structure**

| Path | Kaam |
|---|---|
| `backend/app/main.py` | FastAPI routes, validation, API-key auth, frontend serve karna |
| `backend/app/jobs.py` | Job queue, worker pool, cancel, purane jobs ki safai |
| `backend/app/runner.py` | `myth` ki command banana, safely chalana, raw output lena |
| `backend/app/solc_pick.py` | Pragma padhkar sahi solc version chunna |
| `backend/app/config.py` | Environment variables se settings |
| `backend/tests/` | Fake `myth` ke saath tests (Mythril ki zarurat nahi) |
| `frontend/index.html` | Page ka structure |
| `frontend/style.css` | Design |
| `frontend/script.js` | Upload, preview, scan, polling, result dikhana |

---

## 2. Backend kaise kaam karta hai

Backend **FastAPI** (Python) mein hai. Mythril ko seedha import nahi karta. Woh `myth` command ko
alag process ki tarah chalata hai. Isse heavy analysis server ko block nahi karta.

### 2.1 Settings (`config.py`)
Sab limits environment variables se aati hain, defaults ke saath:

| Setting | Default | Matlab |
|---|---|---|
| `MYTH_BIN` | `myth` | Mythril ka path |
| `WORK_DIR` | `/tmp/mythril-jobs` | Har job ka temp folder yahan banta hai |
| `MAX_CONCURRENT_JOBS` | 2 | Ek saath kitne scan (Z3 bahut RAM leta hai) |
| `MAX_QUEUE_SIZE` | 200 | Queue mein max jobs (page se 100 files aa sakti hain) |
| `MAX_UPLOAD_BYTES` | 512 KB | File size limit |
| `DEFAULT_TX_COUNT` / `MAX_TX_COUNT` | 2 / 4 | Kitne transactions explore karne hain |
| `DEFAULT_EXECUTION_TIMEOUT` / `MAX_...` | 120 s / 900 s | Scan time limit |
| `JOB_TTL_SECONDS` | 3600 | Finished job 1 ghante baad bhula diya jata hai |
| `API_KEY` | (khali) | Set karo to har request par `X-API-Key` chahiye |

### 2.2 API endpoints (`main.py`)

| Method | Path | Kaam |
|---|---|---|
| GET | `/health` | Mythril version, queue stats, limits |
| POST | `/api/v1/analyze/source` | `.sol` file upload, job banta hai, **202** + `job_id` |
| POST | `/api/v1/analyze/bytecode` | EVM bytecode (hex) se scan |
| GET | `/api/v1/jobs/{id}` | Job status aur result (`?wait=N` se long-poll) |
| GET | `/api/v1/jobs/{id}/output.txt` | Mythril ka raw text output |
| DELETE | `/api/v1/jobs/{id}` | Chal rahe job ko cancel, ya khatam job ko delete |
| GET | `/` | Frontend files (StaticFiles, sabse last mein mount) |

### 2.3 Upload par kya checks hote hain (`analyze_source`)
1. Options validate hote hain (tx_count, timeout, module names, solc version ka format).
2. Timeout limits check hoti hain: `0` ya `>= 10 s`, aur max se zyada nahi.
3. File `.sol` honi chahiye, 512 KB se chhoti, UTF-8 text, khali nahi.
4. **`import` allowed nahi.** Import server ke filesystem se resolve hota, isliye single flattened file chahiye.
   Comments aur strings ke andar wale `import` ko ignore kiya jata hai.
5. **Compiler version:** user ne chuna ho to wahi. Nahi to pragma se. Pragma bhi na ho to default `0.8.20`.

### 2.4 Compiler version kaise chunte hain (`solc_pick.py`)
Mythril `^0.4.10` ko exactly `0.4.10` samajhta hai aur bina pragma wali file handle nahi karta.
Isliye backend khud version tay karke `--solv` se deta hai:
1. Pragma padho (comments hata kar).
2. Pehle **installed** solc versions mein se sabse naya match chuno (download nahi lagta).
3. Nahi mila to **downloadable** versions mein se.
4. Kuch bhi na mile to default.

Chuna gaya version job ke `options.solc_version` mein hota hai (API se dekh sakte ho). Page par sirf
Mythril ka output dikhta hai.

### 2.5 Job queue aur workers (`jobs.py`)
- `submit()` har job ke liye ek **unique temp folder** banata hai aur file ko fixed naam
  `contract.sol` se likhta hai. Client ka filename disk par kabhi use nahi hota.
- Job `asyncio.Queue` mein jaata hai (bounded). Queue full ho to **503** + `Retry-After`.
- `MAX_CONCURRENT_JOBS` jitne **worker** queue se job uthate hain.
- Status: `queued` → `running` → `completed` / `failed` / `cancelled`.
  - `completed` ka matlab Mythril chal kar khatam hua. Jo bhi usne print kiya (issues, "No issues",
    ya compile error) woh `result.raw_output` mein hai.
  - `failed` ka matlab server ko scan rokna pada (timeout ya crash). Wajah `error` mein hoti hai.
- **Janitor** task har 60 s mein purane finished jobs hata deta hai.
- Cancel: queued job turant cancel. Running job ka poora process group kill hota hai.

### 2.6 Mythril chalana (`runner.py`)
- Command **list (argv)** ki tarah banti hai, shell string nahi. Isse command injection nahi ho sakta.
  Example: `myth analyze contract.sol --solv 0.5.17 -o text -t 2 --execution-timeout 240 ...`
- `AnalysisOptions.validate()` dobara check karta hai (defence in depth).
- Process alag session mein chalta hai. Timeout ya cancel par solc/z3 bachhe processes bhi mar dete hain
  (Linux par `killpg`, Windows par `taskkill /T`).
- **Hard timeout** = `execution_timeout` (UI mein 300 s). Mythril ko isme se 60 s kam (240 s) milte hain, taaki report print ho sake.
- Mythril job ke temp folder mein, bare file naam `contract.sol` par chalta hai. Isliye output mein
  server ka path nahi aata (`In file: contract.sol:12`).
- Output **jaisa Mythril print karta hai waisa hi** `result.raw_output` mein jata hai: stdout aur stderr
  usi order mein jaise terminal mein dikhte. Koi parsing, sorting ya summary nahi.
- Safety ke liye, agar kabhi server ka temp path output mein aaye to sirf woh path hata diya jata hai.

### 2.7 Security ka summary
- Fixed filenames, no shell, argument validation, no imports.
- Optional API key, constant-time compare (`hmac.compare_digest`).
- Queue, size aur timeout limits. Process group kill.
- Cache-Control `no-cache` taaki browser purana design na dikhaye.

### 2.8 Backend chalane ka tareeka (aapke PC par)
Windows par `pyethash` build fail hota hai, isliye alag folder mein bana hua Mythril venv use ho raha hai:

```powershell
$env:MYTH_BIN = "C:\Diksha\mythril-develop\.venv\Scripts\myth.exe"
$env:WORK_DIR = Join-Path $env:TEMP "mythril-jobs"
$env:MAX_CONCURRENT_JOBS = "3"
& "C:\Diksha\mythril-develop\.venv\Scripts\python.exe" -m uvicorn app.main:app --app-dir "C:\Diksha\mythril scanner\backend" --host 127.0.0.1 --port 8001
```
Phir browser mein **http://127.0.0.1:8001** kholo. Docker se chalana ho to `docker compose up --build` (port 8000).

---

## 3. Frontend kaise kaam karta hai

Frontend plain **HTML + CSS + JavaScript** hai, koi framework nahi. Backend hi inhe serve karta hai,
isliye same origin par chalta hai aur CORS ki zarurat nahi.

### 3.1 Page ka structure (`index.html`)
- **Upload box:** `.sol` files choose ya drag-and-drop (multiple allowed).
- **Preview:** file ke naam ki list (chips) aur neeche code ka box.
- **Controls:** Compiler version dropdown (Auto, 0.8.20 ... 0.4.24) aur **Start scan** button.
- **Result card:** status line aur har file ka alag result section.

### 3.2 File lena (`takeFiles` in `script.js`)
1. Nayi selection purani ko replace karti hai.
2. Skip hoti hain: `.sol` nahi, 512 KB se badi, ya 100 files ke baad wali. Skipped files ka reason dikhta hai.
3. Bachi hui files ka text `file.text()` se padh liya jata hai.
4. Preview box khulta hai aur pehli file dikhti hai.

### 3.3 Preview aur scroll button (haal ka change)
- File list ab **ek column** mein hai, aur ek baar mein **sirf 4 files** dikhti hain (`max-height: 130px`).
- 4 se zyada ho to list ke andar scroll hota hai.
- **"Scroll down ▾"** button tab dikhta hai jab niche aur files baaki hon. Click par ek page neeche jata hai,
  aur aakhri file par pahunchte hi chhup jata hai (`updateMore()`).
- Kisi bhi file ke naam par click karne se uska code preview mein khulta hai.

### 3.4 Scan chalana (`scan()`)
1. Button, file input aur dropdown disable ho jate hain, button par "Scanning…" aata hai.
2. Har file ke liye ek collapsible **result section** banta hai.
3. Agar yahi file isi version ke saath is page visit mein pehle scan ho chuki hai, to **cache** se turant result aata hai.
4. Baaki sab files ka `POST /analyze/source` hota hai (sab ek saath submit). Jis file ka submit fail ho, sirf wahi fail hoti hai.
5. Fir har **2 second** mein har pending file ka `GET /jobs/{id}` hota hai:
   - `running` → "Scanning…"
   - `completed` → "Done" aur Mythril ka raw output
   - `failed` / `cancelled` → "Scan failed" aur server ka error (jaise timeout)
6. Scan ke dauran upar ka status har second update hota hai: "Scanning… 2 of 5 files finished, 34 s".
   Scan khatam hone par yeh line hat jati hai.

Scan settings: `tx_count: 2`, `execution_timeout: 300` seconds (har file ka full scan).

### 3.5 Result dikhana (`showResult`)
- Har file ke liye **sirf Mythril ka raw output** ek box mein dikhta hai, bilkul waisa jaisa Mythril ne
  print kiya. Koi count, summary, compiler info ya note nahi jodta.
- File ke naam ke saath sirf status hota hai: Waiting / Scanning… / Done / Scan failed.
- Server/DOM safety: sab kuch `textContent` se likha jata hai, `innerHTML` kabhi nahi. Isse XSS nahi hota.

---

## 4. Ek example, shuruaat se end tak

1. Aap `Vault.sol` (pragma `^0.5.0`) aur 5 aur files drop karte ho. Preview mein 4 files dikhti hain, baaki ke liye "Scroll down".
2. **Start scan** dabate ho. Browser 6 POST bhejta hai, backend 6 job banata hai (3 chalte hain, 3 queue mein).
3. Backend pragma se `0.5.17` chunta hai aur `myth analyze contract.sol --solv 0.5.17 -o text ...` chalata hai.
4. Browser har 2 s status poochta hai. Jab job `completed` hota hai, Mythril ka raw output dikhta hai
   (jaise `==== External Call To User-Supplied Address ====` aur uske neeche ki details).

## 5. Limitations
- Jobs memory mein hain, server restart par chale jate hain. `--workers 1` hi chalana hai.
- Sirf single flattened file (imports nahi).
- Naya solc version pehli baar download hota hai, to internet chahiye.
- On-chain address scan (`-a`) expose nahi kiya (SSRF risk).

## 6. Tests
```bash
python backend/tests/test_core.py -v
```
Yeh `fake_myth.py` ke saath real runner aur queue test karta hai: raw output bina badlav ke, Mythril errors,
hard-timeout kill, cancel, queue full, argument-injection reject, aur path scrubbing. Mythril ya FastAPI ki zarurat nahi.
