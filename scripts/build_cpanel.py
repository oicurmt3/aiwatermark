#!/usr/bin/env python3
"""Assemble ``dist/cpanel`` — the exact folder that is uploaded to the cPanel host.

    python scripts/build_cpanel.py

The local app (run.cmd / server/app.py) serves ``public/`` and the Python gateway.
The hosted app in the same repo shares that frontend but uses a small PHP API
(cpanel/api.php) that runs the vendored engine through engine/bridge.py, because
this cPanel account has no Passenger / "Setup Python App" feature.

This script also swaps the local-only wording for truthful hosted wording:
on sandgroper.net, files are uploaded to the server (processed there, not kept)
rather than staying "on this computer".
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "dist" / "cpanel"
CPANEL = ROOT / "cpanel"
PUBLIC = ROOT / "public"
VENDOR = ROOT / "vendor" / "watermarks-remover"

# The source HTML (public/index.html) says "runs on this computer" because the
# local app really does. The hosted copy must not repeat that claim.
HOSTED_COPY_CHANGES = [
    (
        "A private, local cleaner for invisible Unicode",
        "A web cleaner for invisible Unicode",
    ),
    (
        "Private by design — runs on this computer",
        "Uploaded over HTTPS — processed on this server, not stored",
    ),
    (
        "No uploads. No accounts. No telemetry.",
        "Files you check are uploaded to this server for processing. No accounts. No stored files. No telemetry.",
    ),
    (
        "Local only — nothing leaves this computer",
        "Uploaded to this server — processed, not stored",
    ),
    (">Local only<", ">Server-processed<"),
    (
        "Nothing is uploaded either way — the work happens on this computer.",
        "Your browser uploads the file to this server; it is processed there and not kept.",
    ),
    (
        "The file stays on this computer from start to finish.",
        "Files are processed on this server and aren't kept.",
    ),
    ("A local front end for", "A web front end for"),
    (">Local web app<", ">Web app<"),
    ("Up to 256 MB per file.", "Up to 32 MB per file."),
]


def hosted_html(html: str) -> str:
    for old, new in HOSTED_COPY_CHANGES:
        if old not in html:
            raise SystemExit(f"hosted copy mismatch — expected string not found: {old!r}")
        html = html.replace(old, new)
    if "this computer" in html:
        raise SystemExit("hosted copy still claims 'this computer' somewhere")
    return html


def main() -> int:
    if not (CPANEL / "api.php").is_file() or not (CPANEL / "engine" / "bridge.py").is_file():
        raise SystemExit("cpanel/ sources are missing")
    if not (VENDOR / "service" / "scripts" / "server.py").is_file():
        raise SystemExit("vendored engine is missing (vendor/watermarks-remover)")

    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)

    # Shared frontend (same single source as the local Python gateway).
    html = (PUBLIC / "index.html").read_text(encoding="utf-8")
    hosted = hosted_html(html)
    (OUT / "index.html").write_text(hosted, encoding="utf-8", newline="\n")
    # The privacy page describes both modes, so the same page works locally and hosted.
    shutil.copy2(PUBLIC / "privacy.html", OUT / "privacy.html")
    shutil.copytree(PUBLIC / "assets", OUT / "assets", ignore=shutil.ignore_patterns("__pycache__"))

    # cPanel backend.
    shutil.copy2(CPANEL / "api.php", OUT / "api.php")
    shutil.copy2(CPANEL / ".htaccess", OUT / ".htaccess")
    shutil.copytree(CPANEL / "inc", OUT / "inc", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(CPANEL / "engine", OUT / "engine", ignore=shutil.ignore_patterns("__pycache__"))
    (OUT / "storage").mkdir()
    shutil.copy2(CPANEL / "storage" / ".htaccess", OUT / "storage" / ".htaccess")

    # Vendored upstream engine (only what the bridge imports; still unmodified).
    upstream = OUT / "engine" / "upstream"
    scripts_out = upstream / "service" / "scripts"
    scripts_out.mkdir(parents=True)
    (upstream / "config").mkdir(parents=True)
    for script in sorted((VENDOR / "service" / "scripts").glob("*.py")):
        shutil.copy2(script, scripts_out / script.name)
    shutil.copy2(VENDOR / "config" / "clean_strategy.json", upstream / "config" / "clean_strategy.json")
    shutil.copy2(VENDOR / "UPSTREAM.json", upstream / "UPSTREAM.json")
    shutil.copy2(VENDOR / "LICENSE", upstream / "LICENSE")

    # Sanity checks: still relative paths, no local-only claims, no dev junk.
    js = (OUT / "assets" / "app.js").read_text(encoding="utf-8")
    if "/api/" in js.replace("http://127.0.0.1:8770/", ""):
        raise SystemExit("built app.js still contains an absolute /api/ path")
    if 'src="/assets/' in hosted or 'href="/assets/' in hosted:
        raise SystemExit("built index.html still uses absolute /assets/ paths")
    if 'href="privacy.html"' not in hosted or not (OUT / "privacy.html").is_file():
        raise SystemExit("built page is missing the privacy notice link/page")
    junk = [p for p in OUT.rglob("*") if p.name == "__pycache__" or p.suffix == ".pyc"]
    if junk:
        raise SystemExit(f"build contains cache junk: {junk[:3]}")

    files = [p for p in OUT.rglob("*") if p.is_file()]
    total = sum(p.stat().st_size for p in files)
    print(f"Built {OUT}")
    print(f"{len(files)} files, {total / 1024:.0f} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
