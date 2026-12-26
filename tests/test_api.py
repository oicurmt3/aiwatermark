"""Integration tests for the Unmark gateway. Standard library only.

Start the app first (``run.cmd`` or ``python server/app.py --no-open``), then:

    python tests/test_api.py

Point it at another instance with UNMARK_URL=http://127.0.0.1:8771.
These tests create no files in the app: every document is inspected and cleaned
through the same HTTP API the browser uses.
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import struct
import unittest
import zlib
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
BASE = os.environ.get("UNMARK_URL", "http://127.0.0.1:8770").rstrip("/")
_URL = urlsplit(BASE)
HOST = _URL.hostname or "127.0.0.1"
PORT = _URL.port or (443 if _URL.scheme == "https" else 80)
SAME_ORIGIN = f"{_URL.scheme}://{HOST}" + ("" if PORT in (80, 443) else f":{PORT}")
BASE_PATH = _URL.path.rstrip("/")  # e.g. "/aiwatermark" for the cPanel subfolder


def request(method: str, path: str, payload=None, headers: dict | None = None, timeout: float = 180):
    """Return (status, headers-lowercased, raw-bytes)."""
    if _URL.scheme == "https":
        conn = http.client.HTTPSConnection(HOST, PORT, timeout=timeout)
    else:
        conn = http.client.HTTPConnection(HOST, PORT, timeout=timeout)
    if BASE_PATH and path.startswith("/"):
        # The local gateway lives at the root; the cPanel app lives in /aiwatermark/.
        path = BASE_PATH + path
    hdrs = dict(headers or {})
    # The shared host answers bare Python http.client requests (no User-Agent)
    # with 418; real browsers/normal clients send these headers.
    hdrs.setdefault("User-Agent", "UnmarkTest/1.0 (local verification)")
    hdrs.setdefault("Accept", "application/json, text/html;q=0.9, */*;q=0.8")
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    try:
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, raw
    finally:
        conn.close()


def jreq(method: str, path: str, payload=None, headers: dict | None = None):
    status, hdrs, raw = request(method, path, payload, headers)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        data = None
    return status, hdrs, data, raw


def fixture(name: str) -> tuple[str, str]:
    """Return (base64, filename) for a fixture."""
    return base64.b64encode((FIXTURES / name).read_bytes()).decode("ascii"), name


def meta() -> dict:
    status, _, data, _ = jreq("GET", "/api/meta")
    assert status == 200 and data and data.get("ok"), (status, data)
    return data


def clean(name: str, options: dict | None = None, *, data_b64: str | None = None):
    b64, fname = fixture(name) if data_b64 is None else (data_b64, name)
    payload = {"file": b64, "name": fname}
    if options is not None:
        payload["options"] = options
    return jreq("POST", "/api/clean", payload)


def inspect(name: str, *, data_b64: str | None = None):
    b64, fname = fixture(name) if data_b64 is None else (data_b64, name)
    return jreq("POST", "/api/inspect", {"file": b64, "name": fname})


def png_chunks(data: bytes):
    """List (type, data) for each PNG chunk, verifying length and CRC."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    out = []
    pos = 8
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        kind = data[pos + 4:pos + 8]
        payload = data[pos + 8:pos + 8 + length]
        (crc,) = struct.unpack(">I", data[pos + 8 + length:pos + 12 + length])
        assert crc == (zlib.crc32(kind + payload) & 0xFFFFFFFF), f"bad CRC for {kind!r}"
        out.append((kind, payload))
        pos += 12 + length
    return out


class GatewayTests(unittest.TestCase):
    def test_meta_describes_app_engine_and_limits(self):
        status, hdrs, data, _ = jreq("GET", "/api/meta")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["app"]["name"], "Unmark")
        self.assertRegex(data["app"]["version"], r"^\d+\.\d+\.\d+")
        self.assertEqual(len(data["upstream"]["commit"]), 40)
        self.assertEqual(data["upstream"]["license"], "MIT")
        self.assertIsInstance(data["capabilities"]["tools"], dict)
        self.assertIsInstance(data["layer_b"]["available"], bool)
        if not data["layer_b"]["available"]:
            self.assertTrue(data["layer_b"]["reason"])
        self.assertGreater(data["limits"]["maxInputBytes"], 1024 * 1024)
        self.assertEqual(hdrs.get("cache-control"), "no-store")
        self.assertNotIn("access-control-allow-origin", hdrs)

    def test_index_has_security_headers_and_loads_own_assets(self):
        status, hdrs, raw = request("GET", "/")
        self.assertEqual(status, 200)
        self.assertTrue(hdrs["content-type"].startswith("text/html"))
        csp = hdrs.get("content-security-policy", "")
        self.assertIn("default-src 'self'", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertIn("script-src 'self'", csp)
        self.assertEqual(hdrs.get("x-content-type-options"), "nosniff")
        # The local gateway sends DENY; the shared host overrides this header to
        # SAMEORIGIN. CSP frame-ancestors 'none' (asserted above) is the real control.
        self.assertIn(hdrs.get("x-frame-options"), ("DENY", "SAMEORIGIN"))
        self.assertEqual(hdrs.get("cache-control"), "no-store")
        page = raw.decode("utf-8")
        # Relative paths so the same UI works at the local gateway root and in
        # the cPanel subfolder (https://sandgroper.net/aiwatermark/).
        self.assertIn('src="assets/app.js"', page)
        self.assertIn('href="assets/app.css"', page)
        self.assertIn("MB per file.", page)
        self.assertIn("How uploads are handled", page)
        self.assertNotIn("http://", page.replace('xmlns="http://www.w3.org/2000/svg"', ""))

        for path, ctypes in [
            ("/assets/app.css", ("text/css",)),
            # Valid JavaScript MIME types: the Python gateway says text/javascript,
            # Apache/PHP commonly says application/javascript.
            ("/assets/app.js", ("text/javascript", "application/javascript")),
            ("/assets/favicon.svg", ("image/svg+xml",)),
        ]:
            s, h, body = request("GET", path)
            self.assertEqual(s, 200, path)
            self.assertTrue(h["content-type"].startswith(ctypes), (path, h["content-type"]))
            self.assertGreater(len(body), 50)

    def test_privacy_notice_is_linked_and_served(self):
        page = request("GET", "/")[2].decode("utf-8")
        self.assertIn('href="privacy.html"', page)
        self.assertIn('aria-label="Choose a file to check"', page)

        status, hdrs, raw = request("GET", "/privacy.html")
        self.assertEqual(status, 200)
        self.assertTrue(hdrs["content-type"].startswith("text/html"))
        self.assertIn("default-src 'self'", hdrs.get("content-security-policy", ""))
        notice = raw.decode("utf-8")
        for phrase in [
            "What happens to your files",
            "How long it is kept",
            "Rate-limit counter",
            "Layer B",
            "github.com/oicurmt3/aiwatermark/issues",
        ]:
            self.assertIn(phrase, notice)

        status, hdrs, raw = request("GET", "/assets/privacy.css")
        self.assertEqual(status, 200)
        self.assertTrue(hdrs["content-type"].startswith("text/css"))

    def test_private_files_are_not_served(self):
        for path in [
            "/server/app.py",
            "/server/runner.py",
            "/storage/tmp/",
            "/storage/dev/server.err.log",
            "/vendor/watermarks-remover/UPSTREAM.json",
            "/vendor/watermarks-remover/service/scripts/server.py",
            "/tests/test_api.py",
            "/.env",
            "/README.md",
            "/assets/",
            "/assets/../server/app.py",
            "/assets/%2e%2e/%2e%2e/server/app.py",
            "/..%2fserver%2fapp.py",
            "/assets/app.js/../../server/app.py",
        ]:
            status, _, _ = request("GET", path)
            # The local Python gateway answers 404; Apache/PHP answers 403 for
            # its denied folders. Either way the file is not served.
            self.assertIn(status, (403, 404), f"{path} -> {status}")

    def test_unknown_api_routes_are_json_404(self):
        status, hdrs, data, _ = jreq("GET", "/api/does-not-exist")
        self.assertEqual(status, 404)
        self.assertEqual(data["ok"], False)
        status, hdrs = request("OPTIONS", "/api/meta")[0:2]
        self.assertNotIn("access-control-allow-origin", hdrs)

    def test_host_header_must_be_loopback(self):
        status, _, data, _ = jreq("GET", "/api/meta", headers={"Host": "evil.example"})
        self.assertEqual(status, 403)
        self.assertEqual(data["ok"], False)

    def test_cross_origin_browser_post_is_rejected(self):
        b64, name = fixture("plain_notes.txt")
        payload = {"file": b64, "name": name}
        for origin in ("http://evil.example", "null", f"{_URL.scheme}://{HOST}.evil.example"):
            status, _, data, _ = jreq("POST", "/api/inspect", payload, headers={"Origin": origin})
            self.assertEqual(status, 403, origin)
            self.assertEqual(data["ok"], False)
        # The same-origin UI is allowed.
        status, _, data, _ = jreq(
            "POST", "/api/inspect", payload, headers={"Origin": SAME_ORIGIN}
        )
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])

    def test_content_type_and_option_validation(self):
        status, _, raw = request("POST", "/api/inspect", headers={"Content-Type": "text/plain"})
        self.assertEqual(status, 415)
        self.assertIn(b"application/json", raw)

        b64, _ = fixture("plain_notes.txt")
        status, _, data, _ = jreq(
            "POST", "/api/clean", {"file": b64, "name": "x.txt", "options": {"rm_rf": True}}
        )
        self.assertEqual(status, 400)
        self.assertIn("Unknown cleaning option", data["error"])

        status, _, data, _ = jreq(
            "POST", "/api/clean", {"file": b64, "name": "x.txt", "options": {"layer_b": "yes"}}
        )
        self.assertEqual(status, 400)
        self.assertIn("must be true or false", data["error"])

        status, _, data, _ = jreq(
            "POST", "/api/inspect", {"file": "not base64!!", "name": "x.txt"}
        )
        self.assertEqual(status, 400)
        self.assertFalse(data["ok"])

    def test_declared_oversize_body_is_refused_without_reading_it(self):
        if meta().get("hosted"):
            self.skipTest("PHP/LiteSpeed consumes the request body before the script runs; the hosted layer enforces its 32 MB limit after reading instead.")
        limit = meta()["limits"]["maxInputBytes"]
        max_body = limit + (limit >> 1)
        conn = http.client.HTTPConnection(HOST, PORT, timeout=15)
        try:
            conn.putrequest("POST", "/api/clean")
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(max_body + 1))
            conn.endheaders()
            resp = conn.getresponse()
            raw = resp.read()
            self.assertEqual(resp.status, 413)
            self.assertIn(b"too large", raw)
        finally:
            conn.close()


class CleaningFlowTests(unittest.TestCase):
    def test_text_inspection_reports_hits_and_redacts_server_paths(self):
        status, _, data, raw = inspect("sample_watermarked.txt")
        self.assertEqual(status, 200)
        self.assertEqual(data["kind"], "text")
        self.assertTrue(data["suspicious"]["verdict"])
        self.assertEqual(data["suspicious"]["classes"]["layer_a_unicode"]["signals"]["actionable_total"], 3)
        self.assertEqual(data["suspicious"]["classes"]["layer_a_unicode"]["signals"]["informational_total"], 1)
        hits = data["report"]["hits"]
        zwsp = next(h for h in hits if h["codepoint"] == "U+200B")
        self.assertEqual(zwsp["count"], 2)
        self.assertNotIn("path", data["report"])
        text = raw.decode("utf-8")
        self.assertNotIn("wm-inspect-", text)
        self.assertNotIn(str(ROOT), text)

    def test_text_clean_defaults_to_deterministic_layer_a(self):
        status, _, data, raw = clean("sample_watermarked.txt")
        self.assertEqual(status, 200, data)
        cleaned = base64.b64decode(data["cleaned"]).decode("utf-8")
        self.assertEqual(cleaned, "Helloworldwithmarks and exotic spaces.\n")
        self.assertNotIn("\u200b", cleaned)
        self.assertNotIn("\u00ad", cleaned)
        self.assertIsNone(data["report"]["layer_b"])
        self.assertEqual(data["report"]["stats"]["removed_count"], 3)
        self.assertEqual(data["report"]["stats"]["replaced_count"], 1)
        self.assertIn("Layer A only", data["report"]["note"])
        self.assertNotIn("wm-clean-", raw.decode("utf-8"))

    def test_text_layer_b_is_explicit_and_errors_are_readable(self):
        available = meta()["layer_b"]["available"]
        status, _, data, _ = clean("sample_watermarked.txt", {"layer_b": True})
        if available:
            self.assertEqual(status, 200, data)
        else:
            self.assertEqual(status, 400)
            self.assertFalse(data["ok"])
            self.assertIn("Layer B", data["error"])

    def test_plain_text_without_marks_is_left_untouched(self):
        status, _, data, _ = inspect("plain_notes.txt")
        self.assertEqual(status, 200)
        self.assertFalse(data["suspicious"]["verdict"])
        self.assertEqual(data["report"]["hits"], [])

        status, _, data, _ = clean("plain_notes.txt")
        self.assertEqual(status, 200)
        self.assertEqual(data["report"]["stats"]["removed_count"], 0)
        self.assertEqual(data["report"]["stats"]["replaced_count"], 0)
        original = (FIXTURES / "plain_notes.txt").read_bytes()
        self.assertEqual(base64.b64decode(data["cleaned"]), original)

    def test_powerpoint_round_trip_and_second_pass_is_unchanged(self):
        status, _, before, _ = inspect("sample_ai.pptx")
        self.assertEqual(status, 200)
        self.assertEqual(before["kind"], "container")
        self.assertTrue(before["suspicious"]["verdict"])
        self.assertTrue(before["report"]["has_c2pa"])
        self.assertTrue(before["report"]["has_ai_metadata"])
        self.assertNotIn("path", before["report"])

        status, _, data, _ = clean("sample_ai.pptx")
        self.assertEqual(status, 200, data)
        self.assertTrue(data["report"]["changed"])
        self.assertFalse(data["report"]["still_has_c2pa"])
        self.assertFalse(data["report"]["still_has_ai_metadata"])
        self.assertEqual(data["report"]["post_findings"], [])
        cleaned_b64 = data["cleaned"]
        cleaned = base64.b64decode(cleaned_b64)
        self.assertTrue(cleaned.startswith(b"PK"))
        self.assertLess(len(cleaned), (FIXTURES / "sample_ai.pptx").stat().st_size)

        status, _, after, _ = inspect("sample_ai.pptx", data_b64=cleaned_b64)
        self.assertEqual(status, 200)
        self.assertFalse(after["suspicious"]["verdict"])
        self.assertFalse(after["report"]["has_c2pa"])
        self.assertFalse(after["report"]["has_ai_metadata"])
        self.assertEqual(after["report"]["findings"], [])

        status, _, second, _ = clean("sample_ai.pptx", data_b64=cleaned_b64)
        self.assertEqual(status, 200)
        self.assertFalse(second["report"]["changed"])
        self.assertEqual(base64.b64decode(second["cleaned"]), cleaned)

    def test_png_clean_removes_generator_tag_and_keep_option_preserves_benign_metadata(self):
        status, _, before, _ = inspect("sample_ai.png")
        self.assertEqual(status, 200)
        self.assertEqual(before["kind"], "image")
        self.assertTrue(before["report"]["has_ai_metadata"])
        self.assertTrue(any("ChatGPT" in f for f in before["report"]["findings"]))

        status, _, data, _ = clean("sample_ai.png")
        self.assertEqual(status, 200, data)
        self.assertTrue(data["report"]["changed"])
        self.assertFalse(data["report"]["still_has_ai_metadata"])
        cleaned = base64.b64decode(data["cleaned"])
        chunks = png_chunks(cleaned)
        self.assertEqual(chunks[0][0], b"IHDR")
        self.assertEqual(chunks[-1][0], b"IEND")
        text_chunks = [payload for kind, payload in chunks if kind in (b"tEXt", b"iTXt", b"zTXt")]
        self.assertEqual(text_chunks, [])
        status, _, after, _ = inspect("sample_ai.png", data_b64=data["cleaned"])
        self.assertEqual(status, 200)
        self.assertFalse(after["suspicious"]["verdict"])
        self.assertFalse(after["report"]["has_ai_metadata"])

        status, _, kept, _ = clean(
            "sample_ai.png", {"keep_non_ai_metadata": True, "strip_all_metadata": False}
        )
        self.assertEqual(status, 200, kept)
        self.assertFalse(kept["report"]["still_has_ai_metadata"])
        kept_chunks = png_chunks(base64.b64decode(kept["cleaned"]))
        values = b"|".join(payload for kind, payload in kept_chunks if kind in (b"tEXt", b"iTXt", b"zTXt"))
        self.assertNotIn(b"Software", values)
        self.assertNotIn(b"ChatGPT", values)
        self.assertIn(b"Author", values)
        self.assertIn(b"Comment", values)

    def test_markdown_frontmatter_provenance_is_removed(self):
        status, _, before, _ = inspect("sample_ai.md")
        self.assertEqual(status, 200)
        self.assertEqual(before["kind"], "container")
        self.assertTrue(before["suspicious"]["verdict"])

        status, _, data, _ = clean("sample_ai.md")
        self.assertEqual(status, 200, data)
        self.assertTrue(data["report"]["changed"])
        cleaned = base64.b64decode(data["cleaned"]).decode("utf-8")
        self.assertNotIn("generator", cleaned)
        self.assertNotIn("ai_generated", cleaned)
        self.assertIn("title: Demo note", cleaned)
        self.assertTrue(cleaned.startswith("---\n"))
        self.assertEqual(len(data["report"]["actions"]), 2)

    def test_svg_metadata_is_removed(self):
        status, _, before, _ = inspect("sample_meta.svg")
        self.assertEqual(status, 200)
        self.assertTrue(before["suspicious"]["verdict"])
        status, _, data, _ = clean("sample_meta.svg")
        self.assertEqual(status, 200, data)
        cleaned = base64.b64decode(data["cleaned"]).decode("utf-8")
        self.assertTrue(data["report"]["changed"])
        self.assertNotIn("<metadata", cleaned)
        self.assertNotIn("C2PA", cleaned)
        self.assertNotIn("ContentCredentials", cleaned)

    def test_unrecognised_format_is_never_cleaned(self):
        b64 = base64.b64encode(b"\x00\x01\x02\x03\x04\x05\x06\x07not a supported format").decode("ascii")
        status, _, data, _ = inspect("mystery.bin", data_b64=b64)
        self.assertEqual(status, 200)
        self.assertEqual(data["kind"], "unknown")
        self.assertFalse(data["suspicious"]["verdict"])

        status, _, data, _ = clean("mystery.bin", data_b64=b64)
        self.assertEqual(status, 400)
        self.assertFalse(data["ok"])
        self.assertIn("unrecognized file format", data["error"])
        self.assertNotIn("cleaned", data)

    def test_server_side_filename_is_sanitised(self):
        b64, _ = fixture("plain_notes.txt")
        status, _, data, raw = jreq(
            "POST", "/api/inspect", {"file": b64, "name": "..\\..\\outside\\plain_notes.txt"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["kind"], "text")
        self.assertNotIn("outside", raw.decode("utf-8"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
