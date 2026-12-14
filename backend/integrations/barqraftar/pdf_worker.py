"""Standalone HTML -> PDF renderer for BarqRaftar documents (our own Goods
Load Sheet) - run as a subprocess, never imported.

Same reason as integrations/playwright_pdf_worker.py (Smartlane's) for
being a separate process: under Daphne on Windows the whole process's
asyncio event-loop policy can't spawn subprocesses, which Playwright's
browser launch needs, and a freshly spawned python.exe doesn't inherit
that. Kept as BarqRaftar's own copy rather than reusing Smartlane's worker
because that one loads a remote URL with Smartlane auth headers; this one
renders HTML we built ourselves, with no network access needed at all.

Deliberately has NO Django imports.

Protocol: one JSON object on stdin - {"html", "context", and optionally
"landscape" (A4 on its side) and "page_numbers" ("Page 1 of 3" at the
foot)}. On success, raw PDF bytes on stdout (exit 0). On failure, a
plain-text message on stderr (exit 1).
"""

import json
import sys
import time

FOOTER = (
    "<div style='width:100%;font-size:8px;color:#64748b;text-align:center;font-family:Arial,sans-serif'>"
    "Page <span class='pageNumber'></span> of <span class='totalPages'></span></div>"
)


def render(html, context, *, landscape=False, page_numbers=False):
    from playwright.sync_api import sync_playwright

    started = time.monotonic()
    extra = {"display_header_footer": True, "header_template": "<span></span>", "footer_template": FOOTER} if page_numbers else {}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page()
            page.set_content(html, wait_until="load", timeout=30000)
            pdf_bytes = page.pdf(
                format="A4",
                landscape=landscape,
                print_background=True,
                margin={"top": "12mm", "bottom": "12mm", "left": "10mm", "right": "10mm"},
                **extra,
            )
        finally:
            browser.close()

    print(
        f"barqraftar pdf render {context} -> {len(pdf_bytes)} bytes in {time.monotonic() - started:.2f}s",
        file=sys.stderr,
    )
    return pdf_bytes


def main():
    payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    try:
        pdf_bytes = render(
            payload["html"], payload.get("context", ""),
            landscape=bool(payload.get("landscape")), page_numbers=bool(payload.get("page_numbers")),
        )
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1
    sys.stdout.buffer.write(pdf_bytes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
