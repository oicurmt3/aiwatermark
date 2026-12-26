"""End-to-end walkthrough of the Unmark web UI with Playwright (optional dev test).

Requires the Playwright Python package and its Chromium build. Start the app first:

    run.cmd
    python tests/e2e_playwright.py

Screenshots, downloads and a failure shot go to storage/e2e/ by default
(override with UNMARK_E2E_ARTIFACTS). Nothing here is needed to *use* the app.
"""

from __future__ import annotations

import os
import struct
import zipfile
import zlib
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
URL = os.environ.get("UNMARK_URL", "http://127.0.0.1:8770/").rstrip("/") + "/"
BASE = URL.rstrip("/")
ARTIFACTS = Path(os.environ.get("UNMARK_E2E_ARTIFACTS", ROOT / "storage" / "e2e"))
SHOTS = ARTIFACTS / "shots"
DOWNLOADS = ARTIFACTS / "downloads"
for folder in (SHOTS, DOWNLOADS):
    folder.mkdir(parents=True, exist_ok=True)

SOURCE_TEXT = "Hello\u200bworld\u00adwith\u200bmarks and\u3000exotic spaces.\n"
CLEAN_TEXT = "Helloworldwithmarks and exotic spaces.\n"

CONSOLE_ERRORS: list[str] = []
RESOURCE_ERRORS: list[str] = []  # generic "Failed to load resource" lines
REQUESTS: list[str] = []


def watch(page, label: str) -> None:
    def on_console(msg):
        if msg.type == "error":
            line = f"{label}: console.error: {msg.text}"
            # The two deliberately simulated 400/500 responses make Chromium log
            # this generic line. Count them separately; they are expected.
            if "Failed to load resource" in msg.text:
                RESOURCE_ERRORS.append(line)
            else:
                CONSOLE_ERRORS.append(line)

    page.on("console", on_console)
    page.on("pageerror", lambda exc: CONSOLE_ERRORS.append(f"{label}: pageerror: {exc}"))
    page.on("request", lambda req: REQUESTS.append(req.url))


def goto_ready(page) -> None:
    page.goto(URL, wait_until="networkidle")
    page.wait_for_selector("#panel-file .dropzone", timeout=20000)


def title(page, panel: str = "#panel-file"):
    return page.locator(f"{panel} .verdict__title")


def shot(page, name: str, *, full: bool = False) -> None:
    page.screenshot(path=str(SHOTS / name), full_page=full)


def active(page) -> dict:
    return page.evaluate(
        """() => { const a = document.activeElement; return {
            tag: a ? a.tagName : null, id: a ? a.id : null,
            cls: a ? a.className : null, text: a ? (a.textContent || '').trim().slice(0, 70) : null }; }"""
    )


def overflow(page) -> int:
    return page.evaluate("document.documentElement.scrollWidth - window.innerWidth")


def png_chunks(data: bytes):
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    out, pos = [], 8
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        kind = data[pos + 4:pos + 8]
        payload = data[pos + 8:pos + 8 + length]
        (crc,) = struct.unpack(">I", data[pos + 8 + length:pos + 12 + length])
        assert crc == (zlib.crc32(kind + payload) & 0xFFFFFFFF), kind
        out.append((kind, payload))
        pos += 12 + length
    return out


def text_chunks(data: bytes) -> bytes:
    return b"|".join(p for k, p in png_chunks(data) if k in (b"tEXt", b"iTXt", b"zTXt"))


def click_download(page, panel: str = "#panel-file"):
    with page.expect_download() as info:
        page.locator(f"{panel} [data-action='download']").click()
    dl = info.value
    dest = DOWNLOADS / dl.suggested_filename
    dl.save_as(str(dest))
    return dl.suggested_filename, dest.read_bytes()


def main() -> None:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)

        # ------------------------------------------------------ light desktop
        ctx = browser.new_context(
            viewport={"width": 1440, "height": 1000},
            color_scheme="light",
            locale="en-US",
            accept_downloads=True,
        )
        ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=BASE)
        page = ctx.new_page()
        watch(page, "light")
        goto_ready(page)

        print("[1] idle, keyboard, skip link")
        expect(page.locator("#tab-file")).to_have_attribute("aria-selected", "true")
        expect(page.locator("#panel-file .dropzone")).to_be_visible()
        expect(page.locator("#install-summary")).to_contain_text("deterministic clean only")
        expect(page.locator("#version-line")).to_contain_text("main@1f8e0f8")
        shot(page, "01-desktop-idle-full.png", full=True)
        shot(page, "01-desktop-idle-fold.png")

        page.keyboard.press("Tab")
        assert (active(page)["cls"] or "").startswith("skip-link"), active(page)
        page.keyboard.press("Enter")
        expect(page.locator("#tool")).to_be_focused()
        page.locator("#tab-file").focus()
        page.keyboard.press("ArrowRight")
        expect(page.locator("#tab-text")).to_have_attribute("aria-selected", "true")
        expect(page.locator("#tab-text")).to_be_focused()
        expect(page.locator("#panel-text")).to_be_visible()
        expect(page.locator("#panel-file")).to_be_hidden()
        page.keyboard.press("ArrowLeft")
        expect(page.locator("#tab-file")).to_have_attribute("aria-selected", "true")
        expect(page.locator("#panel-file .dropzone")).to_be_visible()

        # --------------------------------------------------------- text file
        print("[2] plain-text file: inspect, options, clean, download")
        page.set_input_files("#file-input", str(FIXTURES / "sample_watermarked.txt"))
        t = title(page)
        expect(t).to_have_text("Marks found", timeout=30000)
        expect(page.locator("#panel-file .source__name")).to_have_text("sample_watermarked.txt")
        expect(page.locator("#panel-file .evidence")).to_contain_text("Hidden Unicode")
        expect(page.locator("#panel-file .evidence")).to_contain_text("actionable characters")
        expect(t).to_be_focused()

        tech = page.locator("#panel-file details.more").filter(has_text="Technical findings")
        tech.locator("summary").first.click()
        expect(tech.locator(".findings li")).to_have_count(3)
        expect(tech).to_contain_text("U+200B")
        expect(tech).to_contain_text("Probable")

        opts = page.locator("#panel-file details.more").filter(has_text="Cleaning options")
        opts.locator("summary").first.click()
        expect(opts.locator("input[data-option='normalizeSpaces']")).to_be_checked()
        expect(opts.locator("input[data-option='aggressiveHomoglyphs']")).not_to_be_checked()
        expect(opts.locator("input[data-option='nfkc']")).not_to_be_checked()
        expect(opts).to_contain_text("isn’t set up on this install")
        page.locator("#panel-file .verdict").scroll_into_view_if_needed()
        page.wait_for_timeout(120)
        shot(page, "02-desktop-text-inspected.png")
        shot(page, "02-desktop-text-inspected-full.png", full=True)

        page.locator("#panel-file [data-action='clean']").click()
        expect(t).to_have_text("Your clean copy is ready.", timeout=30000)
        expect(t).to_be_focused()
        expect(page.locator("#panel-file .cleaned-text")).to_have_text(CLEAN_TEXT)
        expect(page.locator("#panel-file .receipt")).to_contain_text("Removed")
        expect(page.locator("#panel-file .receipt")).to_contain_text("Normalized")
        expect(page.locator("#panel-file .fineprint")).to_contain_text("Deterministic clean only")
        page.locator("#panel-file .verdict").scroll_into_view_if_needed()
        page.wait_for_timeout(120)
        shot(page, "03-desktop-text-cleaned.png")
        shot(page, "03-desktop-text-cleaned-full.png", full=True)

        fname, data = click_download(page)
        assert fname == "sample_watermarked.cleaned.txt", fname
        assert data == CLEAN_TEXT.encode("utf-8"), data
        page.locator("#panel-file [data-action='reset']").click()
        expect(page.locator("#panel-file .dropzone")).to_be_visible()
        expect(page.locator("#panel-file .dropzone")).to_be_focused()

        # ---------------------------------------------------------------- PNG
        print("[3] PNG: metadata clean + keep-metadata option")
        page.set_input_files("#file-input", str(FIXTURES / "sample_ai.png"))
        expect(t).to_have_text("Marks found", timeout=30000)
        expect(page.locator("#panel-file .source__meta")).to_contain_text("PNG image")
        expect(page.locator("#panel-file .evidence")).to_contain_text("AI generator metadata")
        opts = page.locator("#panel-file details.more").filter(has_text="Cleaning options")
        opts.locator("summary").first.click()
        expect(opts.locator("input[data-option='keepNonAi']")).not_to_be_checked()
        page.locator("#panel-file [data-action='clean']").click()
        expect(t).to_have_text("Your clean copy is ready.", timeout=30000)
        expect(page.locator("#panel-file .receipt")).to_contain_text("drop chunk tEXt")
        expect(page.locator("#panel-file .fineprint")).to_contain_text("Pixel-level")
        expect(page.locator("#panel-file .alert--warn")).to_have_count(0)
        page.locator("#panel-file .verdict").scroll_into_view_if_needed()
        page.wait_for_timeout(120)
        shot(page, "04-desktop-png-cleaned.png")
        fname, data = click_download(page)
        assert fname == "sample_ai.cleaned.png", fname
        assert text_chunks(data) == b"", text_chunks(data)
        assert png_chunks(data)[-1][0] == b"IEND"
        page.locator("#panel-file [data-action='reset']").click()

        page.set_input_files("#file-input", str(FIXTURES / "sample_ai.png"))
        expect(t).to_have_text("Marks found", timeout=30000)
        opts = page.locator("#panel-file details.more").filter(has_text="Cleaning options")
        opts.locator("summary").first.click()
        opts.locator("input[data-option='keepNonAi']").check()
        expect(opts.locator("input[data-option='keepNonAi']")).to_be_checked()
        page.locator("#panel-file [data-action='clean']").click()
        expect(t).to_have_text("Your clean copy is ready.", timeout=30000)
        fname, data = click_download(page)
        kept = text_chunks(data)
        assert b"Author" in kept and b"Comment" in kept, kept
        assert b"Software" not in kept and b"ChatGPT" not in kept, kept
        page.locator("#panel-file [data-action='reset']").click()

        # -------------------------------------------------------------- PPTX
        print("[4] PowerPoint: inspect, clean, download valid archive")
        page.set_input_files("#file-input", str(FIXTURES / "sample_ai.pptx"))
        expect(t).to_have_text("Marks found", timeout=30000)
        expect(page.locator("#panel-file .source__meta")).to_contain_text("PowerPoint deck")
        expect(page.locator("#panel-file .evidence")).to_contain_text("Provenance metadata")
        expect(page.locator("#panel-file .evidence")).to_contain_text("C2PA content credentials")
        page.locator("#panel-file [data-action='clean']").click()
        expect(t).to_have_text("Your clean copy is ready.", timeout=30000)
        expect(page.locator("#panel-file .alert--warn")).to_have_count(0)
        assert page.locator("#panel-file .changes li").count() >= 1
        shot(page, "05-desktop-pptx-cleaned.png")
        fname, data = click_download(page)
        assert fname == "sample_ai.cleaned.pptx", fname
        dest = DOWNLOADS / fname
        assert zipfile.is_zipfile(dest)
        with zipfile.ZipFile(dest) as zf:
            assert zf.testzip() is None
        page.locator("#panel-file [data-action='reset']").click()

        # --------------------------------------------- unknown and empty file
        print("[5] unknown format and empty file are refused clearly")
        page.set_input_files(
            "#file-input",
            {"name": "mystery.bin", "mimeType": "application/octet-stream",
             "buffer": b"\x00\x01\x02\x03\x04\x05\x06\x07not a supported format"},
        )
        expect(t).to_have_text("We can’t read this file type.", timeout=30000)
        expect(page.locator("#panel-file [data-action='clean']")).to_have_count(0)
        shot(page, "06-desktop-unknown-format.png")
        page.locator("#panel-file [data-action='reset']").click()

        page.set_input_files(
            "#file-input", {"name": "empty.txt", "mimeType": "text/plain", "buffer": b""}
        )
        expect(page.locator("#panel-file .alert--error")).to_contain_text("That file is empty", timeout=30000)
        expect(page.locator("#panel-file .source__name")).to_have_text("empty.txt")
        expect(page.locator("#panel-file [data-action='clean']")).to_have_count(0)
        shot(page, "07-desktop-empty-file.png")

        # ------------------------------------------------------ error recovery
        print("[6] inspection and cleaning failures recover cleanly")
        goto_ready(page)
        calls = {"inspect": 0, "clean": 0}

        def inspect_once(route):
            calls["inspect"] += 1
            if calls["inspect"] == 1:
                route.fulfill(status=500, content_type="application/json",
                              body='{"ok":false,"error":"Simulated inspection failure."}')
            else:
                route.continue_()

        def clean_once(route):
            calls["clean"] += 1
            if calls["clean"] == 1:
                route.fulfill(status=400, content_type="application/json",
                              body='{"ok":false,"error":"Simulated cleaning failure."}')
            else:
                route.continue_()

        page.route("**/api/inspect", inspect_once)
        page.set_input_files("#file-input", str(FIXTURES / "plain_notes.txt"))
        expect(page.locator("#panel-file .alert--error")).to_contain_text(
            "Simulated inspection failure.", timeout=30000
        )
        page.locator("#panel-file .alert--error [data-action='retry-file']").click()
        expect(t).to_have_text("No known marks found", timeout=30000)
        page.unroute("**/api/inspect")

        page.route("**/api/clean", clean_once)
        page.locator("#panel-file [data-action='clean']").click()
        expect(page.locator("#panel-file .alert--error")).to_contain_text(
            "Simulated cleaning failure.", timeout=30000
        )
        expect(t).to_have_text("No known marks found")
        expect(page.locator("#panel-file [data-action='clean']")).to_be_enabled()
        shot(page, "08-desktop-clean-error.png")
        page.locator("#panel-file [data-action='clean']").click()
        expect(t).to_have_text("Nothing needed changing.", timeout=30000)
        page.unroute("**/api/clean")
        expect(page.locator("#panel-file .nochange")).to_contain_text("Nothing in this file needed changing")

        # ----------------------------------------------------------- text tab
        print("[7] text tab: check, edit, clean, copy, download")
        goto_ready(page)
        page.locator("#tab-text").click()
        ta = page.locator("#panel-text #text-input")
        check_btn = page.locator("#panel-text [data-action='inspect-text']")
        expect(ta).to_be_visible()
        expect(check_btn).to_be_disabled()
        ta.fill(SOURCE_TEXT)
        expect(page.locator("#text-count")).to_contain_text("42 characters")
        expect(page.locator("#text-count")).to_contain_text("4 words")
        expect(check_btn).to_be_enabled()
        check_btn.click()
        expect(t := title(page, "#panel-text")).to_have_text("Marks found", timeout=30000)
        expect(page.locator("#panel-text .source__name")).to_have_text("Pasted text")
        expect(t).to_be_focused()

        page.locator("#panel-text [data-action='edit-text']").click()
        expect(ta).to_have_value(SOURCE_TEXT)
        expect(ta).to_be_focused()
        check_btn.click()
        expect(t).to_have_text("Marks found", timeout=30000)

        page.locator("#panel-text .verdict").scroll_into_view_if_needed()
        page.wait_for_timeout(120)
        shot(page, "09-desktop-text-tab-inspected.png")

        page.locator("#panel-text [data-action='clean']").click()
        expect(t).to_have_text("Your clean copy is ready.", timeout=30000)
        expect(page.locator("#panel-text .cleaned-text")).to_have_text(CLEAN_TEXT)
        page.locator("#panel-text .verdict").scroll_into_view_if_needed()
        page.wait_for_timeout(120)
        shot(page, "10-desktop-text-tab-cleaned.png")
        shot(page, "10-desktop-text-tab-cleaned-full.png", full=True)

        page.locator("#panel-text [data-action='copy']").click()
        expect(page.locator("#panel-text [data-copy-label]")).to_have_text("Copied")
        copied = page.evaluate("navigator.clipboard.readText()")
        # Windows clipboards return CRLF line breaks; compare after normalising.
        assert copied.replace("\r\n", "\n") == CLEAN_TEXT, repr(copied)
        fname, data = click_download(page, "#panel-text")
        assert fname == "pasted-text.cleaned.txt", fname
        assert data == CLEAN_TEXT.encode("utf-8")
        page.locator("#panel-text [data-action='reset']").click()
        expect(ta).to_be_visible()
        expect(ta).to_have_value("")
        expect(ta).to_be_focused()
        ctx.close()

        # ----------------------------------------------------------- dark mode
        print("[8] dark mode")
        dark = browser.new_context(
            viewport={"width": 1440, "height": 1000}, color_scheme="dark", locale="en-US"
        )
        dp = dark.new_page()
        watch(dp, "dark")
        goto_ready(dp)
        bg = dp.evaluate("getComputedStyle(document.body).backgroundColor")
        assert bg == "rgb(18, 19, 16)", bg
        shot(dp, "11-dark-idle.png")
        shot(dp, "11-dark-idle-full.png", full=True)
        dp.set_input_files("#file-input", str(FIXTURES / "sample_ai.png"))
        expect(title(dp)).to_have_text("Marks found", timeout=30000)
        dp.locator("#panel-file .verdict").scroll_into_view_if_needed()
        dp.wait_for_timeout(120)
        shot(dp, "12-dark-inspected.png")
        dp.locator("#panel-file [data-action='clean']").click()
        expect(title(dp)).to_have_text("Your clean copy is ready.", timeout=30000)
        dp.locator("#panel-file .verdict").scroll_into_view_if_needed()
        dp.wait_for_timeout(120)
        shot(dp, "13-dark-cleaned.png")
        dark.close()

        # -------------------------------------------------------------- mobile
        print("[9] mobile layout (390 x 844, touch, DPR 2)")
        mob = browser.new_context(
            viewport={"width": 390, "height": 844}, device_scale_factor=2,
            is_mobile=True, has_touch=True, color_scheme="light", locale="en-US",
        )
        mp = mob.new_page()
        watch(mp, "mobile")
        goto_ready(mp)
        assert overflow(mp) <= 1, overflow(mp)
        shot(mp, "20-mobile-idle.png", full=True)
        mp.set_input_files("#file-input", str(FIXTURES / "sample_ai.pptx"))
        expect(mp.locator("#panel-file .verdict__title")).to_have_text("Marks found", timeout=30000)
        assert overflow(mp) <= 1, overflow(mp)
        mp.locator("#panel-file .verdict").scroll_into_view_if_needed()
        mp.wait_for_timeout(150)
        shot(mp, "21-mobile-inspected.png")
        shot(mp, "21-mobile-inspected-full.png", full=True)
        mp.locator("#panel-file [data-action='clean']").click()
        expect(mp.locator("#panel-file .verdict__title")).to_have_text("Your clean copy is ready.", timeout=30000)
        assert overflow(mp) <= 1, overflow(mp)
        mp.locator("#panel-file .verdict").scroll_into_view_if_needed()
        mp.wait_for_timeout(150)
        shot(mp, "22-mobile-cleaned-full.png", full=True)
        mp.locator("#panel-file [data-action='reset']").click()
        mp.locator("#tab-text").click()
        mta = mp.locator("#panel-text #text-input")
        mta.fill(SOURCE_TEXT)
        mp.locator("#panel-text [data-action='inspect-text']").click()
        expect(mp.locator("#panel-text .verdict__title")).to_have_text("Marks found", timeout=30000)
        assert overflow(mp) <= 1, overflow(mp)
        shot(mp, "23-mobile-text-inspected.png", full=True)
        mob.close()

        browser.close()

    assert not CONSOLE_ERRORS, CONSOLE_ERRORS
    assert len(RESOURCE_ERRORS) <= 2, RESOURCE_ERRORS  # only the simulated failures
    external = sorted({u for u in REQUESTS if u.startswith("http") and not u.startswith(BASE)})
    assert not external, f"external requests seen: {external}"
    print(f"E2E OK — {len(REQUESTS)} requests, all to {BASE}; no console or page errors.")
    print(f"Expected resource-error lines from simulated failures: {len(RESOURCE_ERRORS)}")
    print(f"Artifacts: {ARTIFACTS}")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # Best-effort failure evidence for debugging.
        raise
