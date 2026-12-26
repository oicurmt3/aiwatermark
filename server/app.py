#!/usr/bin/env python3
"""Unmark - a local web UI for the vendored watermarks-remover service.

One command starts everything:

    python server/app.py

The process serves the static site in ``public/`` and a small, same-origin API
at ``/api/*``.  It also starts the unmodified upstream Python service as a
child process on a private loopback port, protected by a fresh bearer token
that never leaves this process.

Why a gateway instead of calling the upstream service from the browser:
  * the upstream service has no CORS headers and no static file serving;
  * it defaults text cleaning to a statistical rewrite that needs an LLM,
    while the webapp's honest default is deterministic (Layer A) cleaning;
  * it expects a bearer token when configured, and that token must not be
    handed to the browser.

Files are processed in memory / in temporary folders under ``storage/tmp``
and are never written to a database or sent off this computer by this app.
"""

from __future__ import annotations

import argparse
import errno
import http.client
import importlib.util
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from urllib.parse import unquote, urlsplit

APP_NAME = "Unmark"
APP_VERSION = "1.0.0"

ROOT = Path(__file__).resolve().parent.parent
PUBLIC_DIR = ROOT / "public"
STORAGE_DIR = ROOT / "storage"
TMP_DIR = STORAGE_DIR / "tmp"
UPSTREAM_DIR = ROOT / "vendor" / "watermarks-remover"
UPSTREAM_SCRIPTS = UPSTREAM_DIR / "service" / "scripts"
UPSTREAM_SERVER = UPSTREAM_DIR / "service" / "scripts" / "server.py"
RUNNER = Path(__file__).resolve().parent / "runner.py"
STRATEGY_CONFIG = UPSTREAM_DIR / "config" / "clean_strategy.json"

MAX_INPUT_BYTES = int(os.environ.get("WATERMARKS_MAX_INPUT_BYTES", str(256 << 20)))
MAX_BODY_BYTES = MAX_INPUT_BYTES + (MAX_INPUT_BYTES >> 1)
REQUEST_TIMEOUT = float(os.environ.get("UNMARK_REQUEST_TIMEOUT", "900"))

# Same option names and JSON types the upstream service accepts.  Unknown
# options, or the wrong type, are rejected here as well as upstream.
ALLOWED_CLEAN_OPTIONS: dict[str, type] = {
    "nfkc": bool,
    "aggressive_homoglyphs": bool,
    "normalize_spaces": bool,
    "layer_b": bool,
    "keep_non_ai_metadata": bool,
    "also_layer_a_text": bool,
    "remove_pixel": str,
    "remove_audio_watermark": bool,
    "strip_all_metadata": bool,
    "detect_before": bool,
    "detect_after": bool,
    "deep_images": str,
    "clean_attachments": str,
    "style": str,
    "strategy": str,
}

LOOPBACK_NAMES = {"127.0.0.1", "localhost", "::1"}

CSP = (
    "default-src 'self'; img-src 'self' data: blob:; style-src 'self'; "
    "script-src 'self'; connect-src 'self'; font-src 'self'; object-src 'none'; "
    "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
)
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "X-Robots-Tag": "noindex, nofollow",
}

STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml; charset=utf-8",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
    ".webmanifest": "application/manifest+json; charset=utf-8",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
}


def log(message: str) -> None:
    """Print a short line to stderr without ever printing request bodies or secrets."""
    print(message, file=sys.stderr, flush=True)


class HttpError(Exception):
    """An error that should be returned to the browser as JSON."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


# --------------------------------------------------------------------------
# Upstream engine
# --------------------------------------------------------------------------


def _free_loopback_port() -> int:
    """Ask the OS for a free loopback port, then release it for the child."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class Upstream:
    """The vendored watermarks-remover service, on a private loopback port."""

    def __init__(self) -> None:
        self.port = _free_loopback_port()
        self._token = secrets.token_urlsafe(32)
        self._process: subprocess.Popen[bytes] | None = None

    # -- process lifecycle -------------------------------------------------

    def start(self) -> None:
        env = os.environ.copy()
        env["WATERMARKS_SERVER_API_KEY"] = self._token
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        for name in ("TEMP", "TMP", "TMPDIR"):
            env[name] = str(TMP_DIR)
        cmd = [
            sys.executable,
            "-u",
            str(RUNNER),
            "--host",
            "127.0.0.1",
            "--port",
            str(self.port),
            "--strategy-config",
            str(STRATEGY_CONFIG),
        ]
        try:
            self._process = subprocess.Popen(cmd, cwd=str(UPSTREAM_DIR), env=env)
        except OSError as exc:
            raise RuntimeError(f"could not start the cleaning engine: {exc}") from exc
        self._wait_until_healthy()

    def _wait_until_healthy(self, timeout: float = 30.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            proc = self._process
            if proc is not None and proc.poll() is not None:
                raise RuntimeError(
                    f"the cleaning engine exited during startup (exit code {proc.returncode})"
                )
            try:
                status, raw = self.call("GET", "/health", timeout=2.0)
                if status == 200 and json.loads(raw).get("ok"):
                    return
            except (OSError, ValueError, http.client.HTTPException):
                pass
            time.sleep(0.1)
        raise RuntimeError("the cleaning engine did not become ready within 30 seconds")

    def stop(self) -> None:
        proc = self._process
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except OSError:
                pass

    # -- HTTP client -------------------------------------------------------

    def call(self, method: str, path: str, payload: dict | None = None, timeout: float = 30.0):
        """Call an upstream endpoint. Returns (status, raw response bytes)."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}
        body: bytes | None = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(body))
        try:
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            return response.status, response.read()
        finally:
            conn.close()

    def capabilities(self) -> dict:
        status, raw = self.call("GET", "/capabilities", timeout=30.0)
        if status != 200:
            raise HttpError(502, "The cleaning engine could not report its capabilities.")
        return json.loads(raw)

    def health(self) -> dict:
        status, raw = self.call("GET", "/health", timeout=10.0)
        if status != 200:
            raise HttpError(502, "The cleaning engine is not responding.")
        return json.loads(raw)


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


def _layer_b_status() -> dict:
    """Is the optional statistical (Layer B) rewrite usable in this install?

    Mirrors the checks the upstream service makes before accepting a text
    clean with Layer B enabled.  Nothing here contacts a model or the network.
    """
    backend = os.environ.get("WATERMARKS_REWRITE_BACKEND", "print-prompt").strip()
    reasons: list[str] = []
    if backend not in ("openai-compatible", "ollama"):
        reasons.append("no rewrite backend is configured")
    else:
        if not os.environ.get("WATERMARKS_REWRITE_MODEL"):
            reasons.append("WATERMARKS_REWRITE_MODEL is not set")
        base_url = os.environ.get("WATERMARKS_REWRITE_BASE_URL", "").strip()
        if not base_url:
            reasons.append("WATERMARKS_REWRITE_BASE_URL is not set")
        if backend == "openai-compatible" and not os.environ.get("WATERMARKS_REWRITE_API_KEY"):
            reasons.append("WATERMARKS_REWRITE_API_KEY is not set")
        if base_url:
            host = (urlsplit(base_url).hostname or "").lower()
            if host not in LOOPBACK_NAMES and not _truthy(
                os.environ.get("WATERMARKS_REWRITE_ALLOW_REMOTE")
            ):
                reasons.append(
                    "the configured model is remote; set WATERMARKS_REWRITE_ALLOW_REMOTE=1 to allow it"
                )

    strategy_path = Path(os.environ.get("WATERMARKS_CLEAN_STRATEGY_FILE") or STRATEGY_CONFIG)
    tactics: list[str] = []
    try:
        spec = json.loads(strategy_path.read_text(encoding="utf-8")).get("default_strategy")
        if not spec:
            reasons.append("no default rewrite strategy is configured")
        else:
            tactics = [part.split("@", 1)[0].strip() for part in spec.split(",") if part.strip()]
    except (OSError, ValueError):
        reasons.append("the rewrite strategy file could not be read")

    if "mlm" in tactics and importlib.util.find_spec("transformers") is None:
        reasons.append("the default strategy's MLM step needs the optional transformers package")

    available = not reasons
    remote = False
    if available and backend in ("openai-compatible", "ollama"):
        host = (urlsplit(os.environ.get("WATERMARKS_REWRITE_BASE_URL", "")).hostname or "").lower()
        remote = host not in LOOPBACK_NAMES
    return {
        "available": available,
        "remote": remote,
        "reason": "; ".join(reasons) if reasons else None,
    }


def _read_upstream_info() -> dict:
    try:
        # utf-8-sig tolerates a BOM if the file was written by Windows PowerShell.
        info = json.loads((UPSTREAM_DIR / "UPSTREAM.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        info = {}
    return {
        "repository": info.get("repository", "https://github.com/guillaumemeyer/watermarks-remover"),
        "commit": info.get("commit", ""),
        "shortCommit": (info.get("commit") or "")[:7],
        "license": info.get("license", "MIT"),
    }


# --------------------------------------------------------------------------
# Response sanitising
# --------------------------------------------------------------------------


def _redact(value, needle: str):
    """Remove local temp paths from every string in a report structure."""
    if isinstance(value, str):
        return value.replace(needle, "").replace(needle.replace("\\", "/"), "")
    if isinstance(value, list):
        return [_redact(item, needle) for item in value]
    if isinstance(value, dict):
        return {key: _redact(item, needle) for key, item in value.items()}
    return value


def _sanitize_report(payload: dict) -> dict:
    """Drop server-side filesystem locations before a report reaches the browser."""
    report = payload.get("report")
    if isinstance(report, dict):
        for key in ("path", "input", "output"):
            report.pop(key, None)
        payload["report"] = _redact(report, str(TMP_DIR))
    return payload


# --------------------------------------------------------------------------
# HTTP handler
# --------------------------------------------------------------------------


from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402


class Handler(BaseHTTPRequestHandler):
    server_version = f"Unmark/{APP_VERSION}"
    sys_version = ""
    # HTTP/1.0 closes each connection after one response. That is plenty for a
    # single-user local app and avoids leaving an unread upload body on a
    # keep-alive connection when a request is rejected early.
    protocol_version = "HTTP/1.0"

    # -- plumbing ----------------------------------------------------------

    def log_message(self, fmt: str, *args: object) -> None:
        try:
            log(f"[web] {self.address_string()} {fmt % args}")
        except Exception:
            pass

    @property
    def upstream(self) -> Upstream:
        return self.server.upstream  # type: ignore[attr-defined]

    @property
    def app_port(self) -> int:
        return int(self.server.server_address[1])  # type: ignore[attr-defined]

    def _send(self, status: int, body: bytes, content_type: str, *, extra: dict | None = None,
              cached: bool = False) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store" if not cached else "no-cache")
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)
        if content_type.startswith("text/html"):
            self.send_header("Content-Security-Policy", CSP)
        if extra:
            for key, value in extra.items():
                self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD" and body:
            self.wfile.write(body)

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _not_found(self) -> None:
        self._send_json(404, {"ok": False, "error": "Not found."})

    # -- request guard -----------------------------------------------------

    def _loopback_host(self, value: str) -> tuple[bool, int | None]:
        """Return (is_loopback, port) for a Host header value."""
        try:
            parts = urlsplit("http://" + value)
            hostname = (parts.hostname or "").lower()
            port = parts.port
        except ValueError:
            return False, None
        return hostname in LOOPBACK_NAMES, port

    def _request_allowed(self) -> bool:
        """Reject DNS-rebinding style Host headers and cross-site browser writes."""
        host = self.headers.get("Host", "")
        ok, port = self._loopback_host(host)
        if not ok or (port is not None and port != self.app_port):
            return False
        if self.command == "POST":
            origin = self.headers.get("Origin")
            if origin:
                try:
                    op = urlsplit(origin)
                except ValueError:
                    return False
                if op.scheme != "http" or op.netloc.lower() != host.lower():
                    return False
            site = (self.headers.get("Sec-Fetch-Site") or "").lower()
            if site and site not in ("same-origin", "none"):
                return False
        return True

    # -- verbs -------------------------------------------------------------

    def do_GET(self) -> None:
        if not self._request_allowed():
            self._send_json(403, {"ok": False, "error": "This server only answers local requests."})
            return
        path = urlsplit(self.path).path
        if path == "/api/meta":
            self._handle_meta()
        elif path.startswith("/api/"):
            self._not_found()
        else:
            self._serve_static(path)

    def do_HEAD(self) -> None:
        if not self._request_allowed():
            self._send_json(403, {"ok": False, "error": "This server only answers local requests."})
            return
        path = urlsplit(self.path).path
        if path.startswith("/api/"):
            self._send_json(404, {"ok": False, "error": "Not found."})
        else:
            self._serve_static(path)

    def do_POST(self) -> None:
        if not self._request_allowed():
            self._send_json(403, {"ok": False, "error": "This server only answers local requests."})
            return
        path = urlsplit(self.path).path
        try:
            if path == "/api/inspect":
                body = self._read_json_body()
                payload = self._inspect_payload(body)
                self._forward("/inspect", payload)
            elif path == "/api/clean":
                body = self._read_json_body()
                payload = self._clean_payload(body)
                self._forward("/clean", payload)
            else:
                self._not_found()
        except HttpError as exc:
            self._send_json(exc.status, {"ok": False, "error": exc.message})

    # -- static files ------------------------------------------------------

    def _serve_static(self, raw_path: str) -> None:
        try:
            decoded = unquote(raw_path)
        except Exception:
            self._not_found()
            return
        if decoded in ("", "/"):
            decoded = "/index.html"
        if "\x00" in decoded or "\\" in decoded or ":" in decoded:
            self._not_found()
            return
        parts = [part for part in decoded.split("/") if part not in ("", ".")]
        if not parts or any(part == ".." for part in parts):
            self._not_found()
            return
        # Never serve dotfiles from the public folder (a backstop, like the
        # .htaccess rule). .well-known stays available for ACME challenges.
        if any(
            part.startswith(".") and not (index == 0 and part == ".well-known")
            for index, part in enumerate(parts)
        ):
            self._not_found()
            return
        try:
            public_root = PUBLIC_DIR.resolve()
            candidate = public_root.joinpath(*parts).resolve()
            if not candidate.is_relative_to(public_root) or not candidate.is_file():
                self._not_found()
                return
            data = candidate.read_bytes()
        except OSError:
            self._not_found()
            return
        content_type = STATIC_TYPES.get(candidate.suffix.lower(), "application/octet-stream")
        self._send(200, data, content_type, cached=False)

    # -- API helpers -------------------------------------------------------

    def _read_json_body(self) -> dict:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None or not raw_length.isdigit():
            raise HttpError(411, "A Content-Length header is required.")
        length = int(raw_length)
        if length > MAX_BODY_BYTES:
            limit_mb = MAX_INPUT_BYTES // (1024 * 1024)
            raise HttpError(413, f"That file is too large. The limit is {limit_mb} MB.")
        content_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            raise HttpError(415, "Send JSON with Content-Type: application/json.")
        if length == 0:
            raise HttpError(400, "The request body is empty.")
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise HttpError(400, "The request body is not valid JSON.") from None
        if not isinstance(body, dict):
            raise HttpError(400, "The request body must be a JSON object.")
        return body

    @staticmethod
    def _text_field(body: dict, key: str, *, required: bool = True, max_len: int = 1024) -> str:
        value = body.get(key)
        if value is None:
            if required:
                raise HttpError(400, f"Missing '{key}'.")
            return ""
        if not isinstance(value, str):
            raise HttpError(400, f"'{key}' must be a string.")
        if len(value) > max_len:
            raise HttpError(400, f"'{key}' is too long.")
        return value

    def _inspect_payload(self, body: dict) -> dict:
        payload: dict = {
            "file": self._text_field(body, "file", max_len=MAX_BODY_BYTES),
            "name": self._text_field(body, "name", required=False, max_len=300),
        }
        if body.get("detect") is True:
            payload["detect"] = True
        return payload

    def _clean_payload(self, body: dict) -> dict:
        payload: dict = {
            "file": self._text_field(body, "file", max_len=MAX_BODY_BYTES),
            "name": self._text_field(body, "name", required=False, max_len=300),
        }
        options = body.get("options", {})
        if options is None:
            options = {}
        if not isinstance(options, dict):
            raise HttpError(400, "'options' must be an object.")
        clean: dict = {}
        for key, value in options.items():
            expected = ALLOWED_CLEAN_OPTIONS.get(key)
            if expected is None:
                raise HttpError(400, f"Unknown cleaning option: {key}")
            if expected is bool:
                if not isinstance(value, bool):
                    raise HttpError(400, f"Option '{key}' must be true or false.")
            elif not isinstance(value, str):
                raise HttpError(400, f"Option '{key}' must be a string.")
            clean[key] = value
        # The webapp's default is the private, deterministic clean: Layer A only
        # for text.  Layer B (a statistical rewrite that may call an LLM) must
        # be switched on explicitly by the caller.  A caller who supplies a
        # 'strategy' is already opting in and is left alone.
        if "layer_b" not in clean and "strategy" not in clean:
            clean["layer_b"] = False
        payload["options"] = clean
        return payload

    def _forward(self, path: str, payload: dict) -> None:
        try:
            status, raw = self.upstream.call("POST", path, payload, timeout=REQUEST_TIMEOUT)
        except (TimeoutError, socket.timeout):
            self._send_json(
                504,
                {"ok": False, "error": "The cleaning engine took too long to answer. The file may be very large or complex."},
            )
            return
        except (OSError, http.client.HTTPException) as exc:
            log(f"[web] upstream request failed: {exc!r}")
            self._send_json(502, {"ok": False, "error": "The cleaning engine is not responding. Check the server window."})
            return
        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("not an object")
        except ValueError:
            log(f"[web] upstream returned a non-JSON response (HTTP {status})")
            self._send_json(502, {"ok": False, "error": "The cleaning engine returned an unexpected response."})
            return
        if status == 200 and data.get("ok"):
            self._send_json(200, _sanitize_report(data))
            return
        message = data.get("error") if isinstance(data.get("error"), str) else None
        if status >= 500:
            message = (
                "The cleaning engine hit an unexpected error while processing this file. "
                "It may be malformed or use an unsupported variant. Check the server window for details."
            )
        if not message:
            message = f"The cleaning engine rejected the request (HTTP {status})."
        out_status = status if 400 <= status < 500 else 502
        log(f"[web] upstream error HTTP {status}: {message[:300]}")
        self._send_json(out_status, {"ok": False, "error": message})

    def _handle_meta(self) -> None:
        try:
            health = self.upstream.health()
            caps = self.upstream.capabilities()
        except (OSError, http.client.HTTPException, ValueError, HttpError) as exc:
            log(f"[web] meta failed: {exc!r}")
            self._send_json(503, {"ok": False, "error": "The cleaning engine is not responding."})
            return
        self._send_json(
            200,
            {
                "ok": True,
                "hosted": False,
                "app": {"name": APP_NAME, "version": APP_VERSION},
                "upstream": {
                    **_read_upstream_info(),
                    "name": "watermarks-remover",
                    "version": health.get("version", "dev"),
                },
                "capabilities": caps,
                "layer_b": _layer_b_status(),
                "limits": {"maxInputBytes": MAX_INPUT_BYTES},
            },
        )


def _make_server(port: int, upstream: Upstream) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True  # type: ignore[attr-defined]
    server.upstream = upstream  # type: ignore[attr-defined]
    return server


def _pick_web_port(preferred: int, attempts: int = 20) -> int:
    """Use the preferred loopback port, or the next free one if it is taken."""
    for candidate in range(preferred, preferred + attempts):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            try:
                probe.bind(("127.0.0.1", candidate))
            except OSError as exc:
                if exc.errno in (errno.EADDRINUSE, 10048):
                    continue
                raise
            return candidate
    raise RuntimeError(f"no free port in the range {preferred}-{preferred + attempts - 1}")


def _open_browser(url: str) -> None:
    try:
        webbrowser.open(url, new=2)
    except Exception:
        pass


def _sweep_stale_temp(max_age_seconds: float = 900) -> None:
    """Best-effort cleanup of temp folders a hard-killed earlier run left behind.

    Normal runs remove their own temp folders as each request finishes. Only
    old leftovers inside our own dedicated ``storage/tmp`` folder are touched;
    a running clean that is younger than 15 minutes is left alone.
    """
    cutoff = time.time() - max_age_seconds
    try:
        entries = list(TMP_DIR.iterdir())
    except OSError:
        return
    for entry in entries:
        try:
            if entry.stat().st_mtime >= cutoff:
                continue
            if entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink(missing_ok=True)
        except OSError:
            continue


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the Unmark local web app.")
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("UNMARK_PORT", "8770")),
        help="loopback port for the web UI (default 8770; the next free port is used if taken)",
    )
    parser.add_argument("--no-open", action="store_true", help="do not open the browser on start")
    args = parser.parse_args(argv)

    if sys.version_info < (3, 10):
        print("Unmark needs Python 3.10 or newer.", file=sys.stderr)
        return 1
    if not UPSTREAM_SERVER.is_file():
        print(f"Upstream service not found: {UPSTREAM_SERVER}", file=sys.stderr)
        return 1
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    _sweep_stale_temp()

    upstream = Upstream()
    try:
        web_port = _pick_web_port(args.port)
        server = _make_server(web_port, upstream)
    except OSError as exc:
        print(f"Could not start the web server: {exc}", file=sys.stderr)
        return 1

    url = f"http://127.0.0.1:{web_port}/"
    info = _read_upstream_info()
    print(f"{APP_NAME} {APP_VERSION} - private watermark cleaner", flush=True)
    print(f"Engine: watermarks-remover ({info['shortCommit'] or 'vendored'}, {info['license']})", flush=True)
    print(f"Local URL: {url}", flush=True)

    try:
        upstream.start()
        print("Ready. Press Ctrl+C to stop.", flush=True)
    except Exception as exc:
        print(f"Could not start the cleaning engine: {exc}", file=sys.stderr)
        server.server_close()
        upstream.stop()
        return 1

    def _stop(*_args):
        raise KeyboardInterrupt

    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _stop)
            except (ValueError, OSError):
                pass

    if not args.no_open:
        threading.Timer(0.35, _open_browser, args=(url,)).start()

    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\nStopping...", flush=True)
    finally:
        server.server_close()
        upstream.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
