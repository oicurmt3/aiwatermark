#!/usr/bin/env python3
"""Per-request bridge between the cPanel PHP API and the vendored upstream engine.

    python3 bridge.py meta
    python3 bridge.py inspect   < request.json
    python3 bridge.py clean     < request.json

The upstream service is unmodified.  This file imports its ``server`` module
(safe: ``main()`` only runs under ``__main__``) and calls the same
``_inspect_payload`` / ``_clean_payload`` functions the upstream HTTP API uses.
That keeps the report shapes and the ``suspicious`` verdict identical to the
local gateway while avoiding a long-running Python server on shared hosting.

Output is exactly one JSON object on stdout.  Tracebacks go to stderr, which
the PHP front controller logs; they are never sent to the browser.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent          # <app>/engine
APP_ROOT = HERE.parent                          # <app>
UPSTREAM = HERE / "upstream"                    # vendored watermarks-remover snapshot
SCRIPTS = UPSTREAM / "service" / "scripts"
TMP_ROOT = APP_ROOT / "storage" / "tmp"
STRATEGY_CONFIG = UPSTREAM / "config" / "clean_strategy.json"

APP_VERSION = "1.0.0"
MAX_INPUT_BYTES = int(os.environ.get("UNMARK_MAX_INPUT_BYTES", str(32 << 20)))
LOOPBACK_NAMES = {"127.0.0.1", "localhost", "::1"}
# Optional external tools (Ghostscript, qpdf, exiftool, c2patool, ffmpeg) parse
# untrusted files. The hosted copy runs pure Python instead: PATH is pointed at
# an empty private folder before the engine is imported, so shutil.which()
# finds nothing. Set UNMARK_ALLOW_HELPERS=1 in the server environment only if
# you deliberately want them back. (The local gateway does not use this file.)
ALLOW_HELPERS = os.environ.get("UNMARK_ALLOW_HELPERS", "").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)


def _disable_external_helpers() -> None:
    if ALLOW_HELPERS:
        return
    empty_bin = APP_ROOT / "storage" / "no-helpers"
    try:
        empty_bin.mkdir(parents=True, exist_ok=True)
        os.environ["PATH"] = str(empty_bin)
    except OSError:
        # If the empty folder cannot be made, the engine's tool probes simply
        # behave as before; uploads still work because the Python process is
        # already running.
        pass


# Extensions whose bytes can be checked cheaply before the engine writes a temp
# file. The values come from the upstream detectors' own format names.
_IMAGE_MAGIC = {
    ".png": {"png"},
    ".jpg": {"jpeg"},
    ".jpeg": {"jpeg"},
    ".webp": {"webp"},
    ".avif": {"avif"},
    ".heic": {"heic"},
    ".heif": {"heic"},
    ".bmp": {"bmp"},
    ".gif": {"gif"},
    ".tif": {"tiff"},
    ".tiff": {"tiff"},
}
_BINARY_CONTAINERS = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".xlsx": "xlsx",
    ".pptx": "pptx",
    ".odt": "odt",
    ".epub": "epub",
}


def _check_magic(data: bytes, name: str) -> None:
    """Refuse content that contradicts a known extension before any disk write.

    This is a cheap sanity gate on top of the upstream classifier (which trusts
    known extensions first). Text-like formats (md, html, svg, tex...) and
    unknown extensions are left to the upstream content checks. Detector
    functions are imported lazily from the vendored engine.
    """
    from av_meta import detect_av_format
    from common import looks_binary
    from container_meta import detect_container_format
    from format_dispatch import AV_EXTS, IMAGE_EXTS, TEXT_EXTS
    from image_meta import detect_format as detect_image_format

    suffix = Path(name).suffix.lower()
    if suffix in IMAGE_EXTS:
        actual = detect_image_format(data)
        if actual == "unknown" or actual not in _IMAGE_MAGIC.get(suffix, set()):
            raise ValueError(f"The file contents do not match the {suffix} extension.")
    elif suffix in AV_EXTS:
        if detect_av_format(data) == "unknown":
            raise ValueError(f"The file contents do not match the {suffix} extension.")
    elif suffix in _BINARY_CONTAINERS:
        if detect_container_format(Path("input"), data) != _BINARY_CONTAINERS[suffix]:
            raise ValueError(f"The file contents do not match the {suffix} extension.")
    elif suffix in TEXT_EXTS:
        if looks_binary(data):
            raise ValueError("refusing to treat bytes that look like a binary container as text")


def emit(payload: dict) -> None:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def _redact(value, needle: str):
    """Remove the private temp-folder path from every string in a report."""
    if isinstance(value, str):
        return value.replace(needle, "").replace(needle.replace("\\", "/"), "")
    if isinstance(value, list):
        return [_redact(item, needle) for item in value]
    if isinstance(value, dict):
        return {key: _redact(item, needle) for key, item in value.items()}
    return value


def _sanitize(payload: dict) -> dict:
    report = payload.get("report")
    if isinstance(report, dict):
        for key in ("path", "input", "output"):
            report.pop(key, None)
        payload["report"] = _redact(report, str(TMP_ROOT))
    return payload


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


def _layer_b_status() -> dict:
    """Same readiness check as the local gateway; no network or model calls."""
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


def _upstream_info() -> dict:
    try:
        info = json.loads((UPSTREAM / "UPSTREAM.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        info = {}
    commit = str(info.get("commit", ""))
    return {
        "repository": info.get("repository", "https://github.com/guillaumemeyer/watermarks-remover"),
        "commit": commit,
        "shortCommit": commit[:7],
        "license": info.get("license", "MIT"),
    }


def _build_meta(engine) -> dict:
    return {
        "ok": True,
        "app": {"name": "Unmark", "version": APP_VERSION},
        "upstream": {
            **_upstream_info(),
            "name": "watermarks-remover",
            "version": getattr(engine, "VERSION", "dev"),
        },
        "capabilities": engine.capabilities(),
        "layer_b": _layer_b_status(),
    }


def _clean_options(engine, raw) -> dict:
    """Validate options like the local gateway, then let upstream validate rules."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("'options' must be an object.")
    clean: dict = {}
    for key, value in raw.items():
        expected = engine.ALLOWED_CLEAN_OPTIONS.get(key)
        if expected is None:
            raise ValueError(f"Unknown cleaning option: {key}")
        if expected is bool:
            if not isinstance(value, bool):
                raise ValueError(f"Option '{key}' must be true or false.")
        elif not isinstance(value, str):
            raise ValueError(f"Option '{key}' must be a string.")
        clean[key] = value
    # The local webapp's safe default: deterministic Layer A cleaning for text.
    # Layer B must be opted into with an explicit layer_b:true or a strategy.
    if "layer_b" not in clean and "strategy" not in clean:
        clean["layer_b"] = False
    return engine._parse_clean_options(clean)


def _sweep_stale_temp(max_age_seconds: float = 900) -> None:
    """Remove temp folders left behind by a hard-killed or interrupted request.

    Normal requests remove their own ``TemporaryDirectory`` at the end (the
    upstream code does this). This sweep is the safety net: it runs before any
    request is processed and only touches entries in our dedicated
    ``storage/tmp`` that are older than 15 minutes, so a request that is still
    running is never disturbed.
    """
    cutoff = time.time() - max_age_seconds
    try:
        entries = list(TMP_ROOT.iterdir())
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


def main() -> int:
    sys.dont_write_bytecode = True
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

    try:
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        tempfile.tempdir = str(TMP_ROOT)
        try:
            os.chmod(TMP_ROOT, 0o700)  # POSIX: owner-only access to the temp root
        except OSError:
            pass
        _sweep_stale_temp()
    except OSError:
        traceback.print_exc(file=sys.stderr)
        emit({"ok": False, "error": "The cleaning engine has no writable temporary storage.", "status": 500})
        return 0

    _disable_external_helpers()
    sys.path.insert(0, str(SCRIPTS))
    action = sys.argv[1] if len(sys.argv) > 1 else ""

    try:
        import server as engine
    except Exception:
        traceback.print_exc(file=sys.stderr)
        emit({"ok": False, "error": "The cleaning engine could not start on this server.", "status": 500})
        return 0

    try:
        if action == "meta":
            emit(_build_meta(engine))
            return 0
        if action not in ("inspect", "clean"):
            emit({"ok": False, "error": "Not found.", "status": 404})
            return 0

        try:
            body = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ValueError("The request body is not valid JSON.") from None
        if not isinstance(body, dict):
            raise ValueError("The request body must be a JSON object.")

        data, name = engine._decode_input(body)
        if len(data) > MAX_INPUT_BYTES:
            raise ValueError(
                f"That file is too large. The limit is {MAX_INPUT_BYTES // (1024 * 1024)} MB."
            )
        _check_magic(data, name)

        if action == "inspect":
            result = engine._inspect_payload(data, name, body.get("detect") is True)
        else:
            options = _clean_options(engine, body.get("options", {}))
            result = engine._clean_payload(data, name, options)
        emit(_sanitize(result))
    except ValueError as exc:
        emit({"ok": False, "error": str(exc), "status": 400})
    except Exception:
        traceback.print_exc(file=sys.stderr)
        emit({"ok": False, "error": "The cleaning engine hit an unexpected error.", "status": 500})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
