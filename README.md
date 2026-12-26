# Unmark

A private web app for [watermarks-remover](https://github.com/guillaumemeyer/watermarks-remover): check files and text for hidden AI provenance, then download a cleaned copy. Run it locally and nothing leaves your computer — or use the hosted copy at **<https://sandgroper.net/aiwatermark/>**.

- **Local app** — `run.cmd` starts it at <http://127.0.0.1:8770/>. Files stay on your computer. Limit per file: 256 MB. Most of this README describes the local app; the [hosted deployment](#hosted-deployment-cpanel) section covers the differences.
- **Hosted copy** — <https://sandgroper.net/aiwatermark/> runs on the sandgroper.net server. Files are uploaded there to be processed and are not stored. Limit per file: 32 MB. It is public: anyone with the URL can use it, so use the local app for anything confidential.

The full [privacy & data handling notice](public/privacy.html) — also live at <https://sandgroper.net/aiwatermark/privacy.html> — explains what is received, how long it is kept, what the hosting logs contain and how the local app differs.

![Unmark privacy & data handling notice](docs/screenshots/privacy.png)

![Unmark's start screen (local app)](docs/screenshots/home.png)

## Start it

**You need:** Windows 10/11 and Python 3.10 or newer (this machine has 3.12). Nothing to install: the app uses only the Python standard library and vendored files in this folder.

1. Double-click **`run.cmd`** in this folder (or run `.\run.cmd` in a terminal).
2. It prints `Local URL: http://127.0.0.1:8770/` and opens that page in your default browser.
3. Keep the console window open while you use it. Press **Ctrl+C** there (or close the window) to stop.

Useful variations:

| What | How |
| --- | --- |
| Don't open a browser automatically | `.\run.cmd --no-open`, then visit the printed URL |
| Use another port | `.\run.cmd --port 8780` or set `UNMARK_PORT=8780` |
| Port already in use | It quietly tries the next free port (8771, 8772…) and prints the real URL |
| Run without the `.cmd` wrapper | `python server\app.py --no-open` |

If you want it running every time you log in, make a shortcut to `run.cmd` and put it in your Startup folder — or just start it when you need it.

## How to use it

**File tab** — drop a file on the box or choose one. The check starts by itself.

1. **Check** shows a plain verdict and what was found: provenance metadata, hidden Unicode characters, and so on. Expand **Technical findings** for the raw list with a confidence label on each line.
2. **Cleaning options** are optional. The defaults are sensible; read what each one does before changing it.
3. Press **Clean this file**. You get a success screen with a preview or a receipt of what changed, the before/after size, and any marks the clean could **not** remove.
4. Press **Download cleaned file**. The download is always a new copy (`notes.cleaned.txt`, `photo.cleaned.png`, …); your original is never modified.

**Text tab** — paste or type text, press **Check text**, then **Clean text**. You can edit the original and re-check it, copy the cleaned text, or download it as a `.txt` file.

![Checking a text file: verdict, evidence and options](docs/screenshots/inspected.png)

![Cleaned text with a before/after receipt and copy/download actions](docs/screenshots/cleaned.png)

Dark mode follows your system setting, and the layout is responsive down to a phone-sized window:

![Cleaned view in dark mode](docs/screenshots/dark.png)
![Inspected PowerPoint on a 390 px wide screen](docs/screenshots/mobile.png)

Try it with the files in `tests\fixtures\` (for example `sample_ai.pptx`, `sample_ai.png`, `sample_watermarked.txt`).

### What gets cleaned

- **Invisible Unicode (Layer A), deterministically:** zero-width spaces, soft hyphens, tag characters, bidi tricks, and look-alike spaces. For plain text and pasted text this is the default and only rewrite in this install. Document text (Word, PowerPoint, Excel, PDF text, ODT, HTML, Markdown, EPUB, SVG) also gets this pass.
- **AI provenance metadata:** C2PA / Content Credentials, generator tags such as `Software=ChatGPT`, `docProps` creator/application fields, frontmatter keys like `generator` or `ai_generated`, JSON-LD / meta tags, and embedded media markers inside supported containers.
- **Supported families:** plain text and source code, PNG / JPEG / WebP / AVIF / HEIC / BMP / GIF / TIFF, PDF, DOCX / XLSX / PPTX / ODT / EPUB, SVG / HTML / Markdown / LaTeX, MP4 / MOV / M4A / WAV / MP3 / FLAC and more. The upstream [README](vendor/watermarks-remover/README.md) has the full matrix and caveats.

### What this install does **not** do

Honesty matters more than a green tick here. The app says the same things in its **Honest limits** section.

- **Statistical text watermarks are not tested or rewritten.** Token-sampling marks live in word choice, not characters or metadata. Removing them needs Layer B, an optional LLM rewrite step. It is **not configured** on this install, so the UI offers only deterministic cleaning. If you configure a backend (below), a clearly labelled opt-in checkbox appears.
- **Pixel-level and visible watermarks are not removed.** SynthID-style pixel signals and visible logos in images/video need heavier optional backends; the standard clean strips embedded metadata only. Destructive audio watermark chains and per-frame video purification are not run by this clean either.
- **Optional helper tools vary by install.** The local app found none of `c2patool`, `exiftool`, `qpdf`, `ghostscript` or `ffmpeg` on this machine; it probes them at startup and lists what it finds. The hosted copy deliberately disables helper programs entirely and runs pure Python (Ghostscript is installed on the host but is never invoked), so PDFs and similar formats get a best-effort clean and any residual finding is shown after cleaning. PDF structural cleanup is most reliable with `qpdf` and `exiftool`.
- **“No marks found” is not proof of anything.** It means nothing matched the specific checks Unmark ran. It says nothing about human authorship or about marks those checks don't cover.
- **Use it on content you own.** Removing a provenance mark doesn't change any platform rule or disclosure duty that applies to you.

## Cleaning options, explained

| Option | Default | What it really does |
| --- | --- | --- |
| Keep ordinary metadata (images/audio/video) or ordinary document properties | Off | Off removes **all** embedded metadata, not just AI-looking fields. On keeps benign things like camera info, author, title and comments. |
| Clean hidden characters in document text | On | Applies the invisible-Unicode clean to text inside documents (slides, cells, notes, PDF text…). |
| Normalize exotic spaces | On | Turns wide and other look-alike spaces into ordinary spaces. |
| Normalize look-alike letters | Off | An aggressive, visible swap of confusable letters from other alphabets. Review the result; it can change names or symbols. |
| Apply NFKC Unicode normalization | Off | A deeper compatibility normalization that can change formatting and some symbols. |
| Rewrite wording… (Layer B) | Hidden unless configured | Sends text through the configured model to help weaken statistical watermarks. Best-effort, not a guarantee. |

### Optional: turn on Layer B (statistical rewrite)

The upstream service reads these environment variables (see its `.env.example` documentation in the vendored README):

```powershell
$env:WATERMARKS_REWRITE_BACKEND = "ollama"           # or "openai-compatible"
$env:WATERMARKS_REWRITE_MODEL   = "llama3.2"
$env:WATERMARKS_REWRITE_BASE_URL = "http://127.0.0.1:11434"
# openai-compatible also needs WATERMARKS_REWRITE_API_KEY (env only, never put keys in a URL)
.\run.cmd
```

The default strategy (`paraphrase@0.8,mlm@0.2`) also needs the optional `transformers` Python package for its MLM step. Restart the app after changing these; the options panel only offers Layer B when the gateway's readiness check passes. If you point it at a remote model address, the UI warns that your text leaves this computer (and upstream requires `WATERMARKS_REWRITE_ALLOW_REMOTE=1`).

Optional helper tools (`exiftool`, `qpdf`, `c2patool`, `ghostscript`, `ffmpeg`) are picked up automatically when they are on `PATH`; restart the app and the **This install** status line updates.

## Privacy: what happens to your files

**Local app (`run.cmd`)**

- Both servers bind **127.0.0.1 only**. The browser loads no CDN, webfont, analytics or third-party script; a test confirmed every request went to the local origin.
- The browser talks only to the gateway (`server/app.py`). The gateway starts the vendored engine on a random loopback port with a fresh random bearer token each launch; that token never reaches the browser. Requests to the engine without it get `401`.
- Files are sent as JSON to the local API and processed in memory/temp files. Nothing is written to a database, and there is no account or history. Leaving the page discards the result.
- Temporary files live in `storage\tmp` (never web-served) and are removed as each request ends. Leftovers from a hard-killed run older than 15 minutes are swept at the next startup.
- The gateway rejects non-loopback `Host` headers, cross-site browser POSTs, wrong content types, oversized bodies and unknown options; it strips server-side paths from reports. The UI inserts report text with `textContent`, never raw HTML.
- **One exception to “nothing leaves this computer”:** if you explicitly configure Layer B with a remote model, the text you choose to clean is sent to that model. The checkbox help text tells you so. The default install only uses deterministic local cleaning.

**Hosted copy (<https://sandgroper.net/aiwatermark/>)**

- A file you check there is **uploaded over HTTPS to the sandgroper.net cPanel account** and processed on that server. The UI wording on the hosted copy says so (files are “processed on this server, not stored”) instead of claiming they stay on your computer.
- Nothing is written to a database; there is no account or history. The PHP API runs the vendored engine as a short-lived Python 3.12 process per request (`proc_open`). The engine works in `storage/tmp` inside the app folder (denied by `.htaccess` + rewrite rule) and removes it when the request finishes.
- If a request is interrupted, the next hosted request removes any temp entry older than 15 minutes (the bridge sweeps `storage/tmp` before doing its work). Per-request folders are randomly named and owner-only (0700); `storage/tmp` itself is 0700 as well.
- `inspect` and `clean` are limited per address to **60 calls per 10 minutes**; each counter is a small file keyed by a salted one-way hash of the IP, and idle counters are removed after about 20 minutes. Loopback (local development) is exempt. The hosted page also loads no CDN, webfont, analytics, or third-party script. `inc/`, `engine/` and `storage/` are not web-readable (403); CSP and the other security headers come from the app's `.htaccess`. The API rejects cross-origin POSTs, wrong content types and oversized bodies, and reports have server paths removed. The browser-side text is inserted with `textContent`, never raw HTML.
- The hosted copy is **public**: anyone with the URL can use it and there is no login. It accepts files up to 32 MB. Don't send confidential material there — use the local app for that. Layer B is not configured on the hosted copy either.
- The hosted page carries a **Privacy & data handling** link in its footer. The notice covers retention, hosting access logs, error logs, the rate-limit counter and the fact that Layer B is off; it lives in [public/privacy.html](public/privacy.html) and is served at `/aiwatermark/privacy.html`.

## Files

```text
run.cmd                     launcher (finds py -3 or python)
public/                     the web docroot served by the gateway
  index.html, privacy.html, assets/app.css, assets/app.js, assets/privacy.css, assets/favicon.svg
  .htaccess                 dotfile-deny backstop if Apache ever serves this folder
server/app.py               stdlib gateway: static files, /api/* proxy, process lifecycle, guards
server/runner.py            launches the unmodified engine with safe temp-dir handling
cpanel/                     hosted backend: api.php, inc/bootstrap.php, engine/bridge.py, .htaccess files
scripts/build_cpanel.py     assembles dist/cpanel from public/ + cpanel/ + vendor/ (with hosted wording)
dist/cpanel/                built upload folder (gitignored)
vendor/watermarks-remover/  pinned upstream snapshot (service scripts, config, LICENSE, README)
  UPSTREAM.json             repo, commit, fetch date, provenance
tests/test_api.py           19 stdlib integration tests (local gateway or live HTTPS URL)
tests/e2e_playwright.py     optional full browser walkthrough (Playwright)
tests/fixtures/             sample files used by the tests
storage/                    runtime only (gitignored): tmp/, e2e artifacts, deploy scratch
```

## Why there is a small gateway

The upstream project is an agent skill plus a stdlib HTTP service — it has no web page, no CORS headers, and no static file serving. Its `/clean` also defaults plain-text cleaning to Layer B, which fails with a 400 unless an LLM backend is configured.

`server/app.py` fills exactly those gaps without editing the upstream code: it serves the UI, proxies only `/api/meta`, `/api/inspect` and `/api/clean`, whitelists options, adds the same-origin/security guards, hides local temp paths, and sends `layer_b: false` by default so a local click never silently calls a model. `server/runner.py` points all temp work at `storage/tmp` and works around a Windows quirk: Python's `tempfile.mkdtemp` stamps an owner-only ACL that the restricted token this project was developed under cannot write to, so the runner creates temp folders with the parent's inherited permissions instead.

## Hosted deployment (cPanel)

Live: **<https://sandgroper.net/aiwatermark/>** — the app folder is `/home/perthrel/sandgroper.net/aiwatermark` on the sandgroper.net cPanel account.

The account does **not** have cPanel's Passenger / "Setup Python App" feature (`PassengerApps` is denied), so the hosted copy is a PHP front end for the same vendored engine:

- `public/` is the one shared frontend. `scripts/build_cpanel.py` swaps the local-only wording for truthful hosted wording (no "runs on this computer" or unqualified "private" claims; the hosted page says files are uploaded over HTTPS for processing on the server and not stored) and adds the PHP/engine files. `dist/cpanel/` is the exact 53-file upload folder (~1.1 MB); it includes the shared privacy page at `/privacy.html`. The hosted hero, notes and dynamic work text all say "uploaded to this server", and the privacy page's log table states that filenames are not in request URLs/access logs and that the hosting provider's retention applies.
- `cpanel/api.php` + `cpanel/inc/bootstrap.php` serve the same-origin `api/meta`, `api/inspect` and `api/clean` endpoints. They check the Host, same-origin POSTs, content type and the 32 MiB limit, apply a per-IP rate limit (60 inspect/clean calls per 10 minutes), a **3-slot concurrency cap** (flock slots; 429 + `Retry-After` when busy) and then run `cpanel/engine/bridge.py` through `proc_open` (the host disables `exec`/`shell_exec`, but `proc_open` works). The bridge imports the upstream `server` module and calls its `_inspect_payload` / `_clean_payload` functions, so the report shape and `suspicious` verdict match the local gateway. Text cleaning still defaults to `layer_b: false`.
- `engine/upstream/` is the same pinned upstream snapshot (`.py` scripts, strategy config, license, `UPSTREAM.json`). `inc/`, `engine/` and `storage/` are denied by `.htaccess` plus a rewrite rule; CSP and the other security headers live in `cpanel/.htaccess`. `storage/tmp` is the only writable temp area and is emptied as each request ends.
- Host facts at deploy (2026-12-26): PHP 8.3.38 on LiteSpeed, Python **3.12.16** at `/opt/alt/python312/bin/python3.12`, `post_max_size` 128 MB, `memory_limit` 256 MB, `max_execution_time` 300 s. The hosted limit is **32 MiB per file** (48 MiB JSON envelope; bridge deadline 280 s); the local app keeps 256 MiB.
- Hosted helpers: **none by design.** `engine/bridge.py` points `PATH` at the empty `storage/no-helpers` folder before importing the engine, so Ghostscript (which is installed on the host) and any other helper binary are never invoked on hosted uploads; that also makes the capability list report none. `UNMARK_ALLOW_HELPERS=1` in the server environment would re-enable them, but the hosted deployment does not set it. Layer B is not configured.
- The hosted privacy page has an **Upload safeguards** section covering the 32 MiB cap, format checks, private random temp folders, the disabled helper binaries, timeout/shell-free execution and inline results. The public page copy is generated from `public/privacy.html`; see the hosted capability line in the **This install** summary (it reports no optional helpers).
- The main page now carries a **static safeguards line** (visible without JavaScript): the size cap, the accepted format families, the private-temp deletion note and a "How uploads are handled" link to the privacy section. It says "Up to 32 MB per file" on the hosted build and 256 MB locally. Before writing any temp file, `bridge.py` also runs a magic-byte guard: content that contradicts a known image/AV/binary-document extension is rejected with 400, as is binary data posing as text; text-like formats and unknown extensions stay with the upstream content checks. Concurrency is capped at **three** inspect/clean jobs at once; a fourth gets 429 + `Retry-After` rather than queueing.
- To rebuild after changing the frontend/backend: `python scripts/build_cpanel.py`, then upload the contents of `dist/cpanel/` into the app folder. No server-side config, database or secret is needed. `UNMARK_PYTHON` is a local-development override for the interpreter path only (the hosted default is `/opt/alt/python312/bin/python3.12`).

![Hosted copy: same UI, wording reflects that files are processed on the server and not stored](docs/screenshots/hosted.png)

## Tests

With the local app running on port 8770:

```powershell
python tests\test_api.py
python tests\e2e_playwright.py   # optional; needs Python Playwright + Chromium

# Point the same checks at another gateway, the local PHP build, or the hosted copy:
$env:UNMARK_URL = "https://sandgroper.net/aiwatermark"
python tests\test_api.py
```

The test helper follows the URL's path prefix, uses HTTPS when the URL is `https://`, and sends browser-like headers. The hosted run skips one gateway-only check (rejecting an oversized `Content-Length` before reading the body), which the PHP/LiteSpeed layer cannot promise.

Verified on 2026-12-26:

- **Local gateway — 19/19 API tests pass**: guards, static exposure (private files are 404), the privacy page + footer link + labeled file input, text/PNG/PPTX/Markdown/SVG round-trips, keep-metadata behaviour, idempotent second clean, unknown-format refusal, path redaction. The full Playwright walkthrough passes: inspection, options, cleaning, downloads, copy to clipboard, error recovery, unknown/empty files, keyboard tabs + skip link, dark mode and a 390 px mobile viewport; 41 requests, all local, no console or page errors.
- **Built cPanel copy on a local PHP 8.3 dev server — 18 API tests pass, 1 skipped** (the gateway-only pre-read oversize check) **and the same Playwright walkthrough passes**. The PHP rate limiter was also unit-tested (the 61st call from a synthetic address gets a 429 JSON response), the bridge sweep was tested (two-hour-old temp folder removed, fresh one kept), the magic-byte guard was tested (mismatched image/PDF/text-as-binary rejected with 400 while every valid fixture still passes) and the concurrency cap was tested (the 4th simultaneous call got the busy 429; a slot was available after release).
- **Live HTTPS checks** — page, assets, `/api/meta`, `/api/inspect`, `/api/clean`, PNG detection, cross-origin/content-type rejections and the 403/404 deny rules all responded correctly over `https://sandgroper.net/aiwatermark/`. After a temporary host-firewall block (triggered by the automated burst) was cleared, the updated build was checked live: `privacy.html` and `assets/privacy.css` return 200 with CSP, the footer privacy link and labeled file input are present, meta is hosted with a 32 MiB limit, inspect/clean still return the expected results, cross-origin POST gets 403, `storage/tmp` is empty after requests, and the hashed rate-limit counter exists in `storage/ratelimit`. The full automated live suite was not rerun, to stay well inside the host firewall and the new 60-per-10-minute limit. A later light live check confirmed the round-3 hardening too: the static "Up to 32 MB per file" safeguards line and the privacy bullets are live, a valid text inspect still finds its 3 marks, and PNG bytes named `.jpg` or `.txt` get a 400 from the new content guard; `storage/slots` and `storage/no-helpers` were created and `storage/tmp` stayed empty.
- **axe-core accessibility audit: 0 violations** across 8 states (light/dark, desktop/mobile, idle/inspected/cleaned), WCAG 2.0–2.2 AA + best-practice tags.

Screenshots from the walkthrough live in `storage/e2e/shots/` (gitignored).

## Upstream, license and thanks

- [guillaumemeyer/watermarks-remover](https://github.com/guillaumemeyer/watermarks-remover) by Guillaume Meyer and contributors — MIT. The vendored copy is unmodified: `main` at commit `1f8e0f807369e5a988a92ebc3aa5f0b21cfb083a`, fetched 2026-12-26. The latest tagged release at that time was v0.7.0; `main` contains later fixes. The full upstream docs and changelog are in `vendor/watermarks-remover/README.md`; its MIT license is in `vendor/watermarks-remover/LICENSE`.
- The gateway, web UI and tests in this folder were written for this install. Keep the upstream MIT notice with any copy you share.

Trouble starting? If `py` and `python` both fail, install Python 3.10+ from python.org and tick “Add python.exe to PATH”. If the page says the cleaning engine is not responding, look at the console window the app was started from — it shows the engine's log. To remove the app, stop it with Ctrl+C and delete this folder.
