"""Exercise the current workspace against an isolated Local Forge stack."""

import argparse
import json
import re
from uuid import uuid4

from playwright.sync_api import Browser, Page, expect, sync_playwright

from verification.check_workspace_browser import fixture


def ask(page: Page, question: str):
    page.get_by_role("textbox", name="Question").fill(question)
    page.get_by_role("button", name="Send", exact=True).press("Enter")
    return page.get_by_role("article", name=question, exact=True)


def upload(page: Page, records: list[str], name: str, content: bytes) -> str:
    dialog = page.get_by_role("dialog", name="Upload a PDF")
    dialog.get_by_label("PDF file").set_input_files(
        {"name": name, "mimeType": "application/pdf", "buffer": content}
    )
    with page.expect_response(
        lambda response: (
            response.request.method == "POST"
            and response.url.endswith("/api/documents")
        )
    ) as submitted:
        dialog.get_by_role("button", name="Upload PDF").click()
    assert submitted.value.status == 202
    document_id = submitted.value.json()["document_id"]
    records.append(document_id)
    return document_id


def leave_activity(page: Page) -> None:
    shown = page.get_by_role("dialog", name="Activity")
    expect(shown).to_be_visible()
    shown.get_by_role("button", name="Close", exact=True).click()


def open_library_document(page: Page, origin: str, document_id: str) -> None:
    page.goto(f"{origin}/?document={document_id}")
    expect(page.get_by_role("button", name="Ask about this PDF")).to_be_enabled(
        timeout=90_000
    )


def workspace(browser: Browser, origin: str, records: list[str], *, live: bool) -> str:
    token = uuid4().hex[:6].upper()
    filename = f"Release meter {token}.pdf"
    second_name = f"Release equipment inventory {token}.pdf"
    question = f"What color is the case of the {token} field meter?"
    errors = []
    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        assert page.request.get(f"{origin}/api/documents").json()["items"] == [], (
            "Use a fresh isolated database for the current-workspace check."
        )
        page.goto(f"{origin}/ask")
        cta = page.get_by_role("button", name="Upload a PDF", exact=True)
        cta.press("Enter")
        assert page.url.endswith("/ask")
        sample = f"The {token} field meter has a cobalt blue case."
        appendix = "\n".join(f"Inventory record {number}" for number in range(40))
        first_id = upload(
            page,
            records,
            filename,
            fixture(f"{sample}\n{appendix}", "Calibration.", "Final page."),
        )
        leave_activity(page)
        open_library_document(page, origin, first_id)
        page.get_by_role("link", name="Open PDF preview").click()
        expect(page).to_have_url(re.compile(f"/documents/{first_id}/?$"))
        text_page = page.get_by_role("combobox", name="Jump to extracted text page")
        text_page.select_option("3")
        text_page.select_option("2")
        page.locator("#text-page-2").evaluate(
            "() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
        )
        expect(text_page).to_have_value("2")
        expect(page.locator('[aria-labelledby="text-page-2"]')).to_be_focused()

        page.goto(origin)
        page.get_by_role("button", name="Upload PDF", exact=True).click()
        second_id = upload(
            page,
            records,
            second_name,
            fixture("The hand tools are stored in bin seven."),
        )
        leave_activity(page)
        open_library_document(page, origin, second_id)

        page.goto(origin)
        page.get_by_role("button", name="Upload PDF", exact=True).click()
        upload(
            page, records, "Damaged release fixture.pdf", b"%PDF-1.7\nthis is not a PDF"
        )
        activity = page.get_by_role("dialog", name="Activity")
        expect(
            activity.get_by_text(re.compile("malformed or unreadable"))
        ).to_be_visible(timeout=45_000)
        expect(
            activity.get_by_role("button", name="Copy diagnostic details")
        ).to_be_visible()
        leave_activity(page)

        page.goto(f"{origin}/ask")
        page.get_by_role("button", name=re.compile("^PDF scope,")).click()
        scope = page.get_by_role("dialog", name="Choose PDFs to ask")
        scope.get_by_role("checkbox", name=filename, exact=True).check()
        scope.get_by_role("checkbox", name=second_name, exact=True).check()
        scope.get_by_role("button", name="Use selected PDFs").click()
        if not live:
            citation = {
                "chunk_id": str(uuid4()),
                "document_id": first_id,
                "filename": filename,
                "page_number": 1,
                "start_offset": 0,
                "end_offset": len(sample),
            }
            events = [
                {
                    "type": "paragraph",
                    "text": "The case is cobalt blue.",
                    "citations": [citation],
                },
                {"type": "done", "outcome": "answered"},
            ]
            page.route("**/api/documents/ask", lambda route: stream(route, events))
        with page.expect_request(
            lambda request: request.url.endswith("/api/documents/ask")
        ) as sent:
            turn = ask(page, question)
        assert first_id in sent.value.post_data and second_id in sent.value.post_data
        answer = turn.get_by_role("region", name="Answer")
        timeout = 270_000 if live else 15_000
        expect(answer).to_contain_text(re.compile("cobalt blue", re.I), timeout=timeout)
        source = answer.get_by_role("link", name=re.compile(re.escape(filename)))
        expect(source).to_be_visible(timeout=timeout)
        path = source.get_attribute("href")
        assert path and path.startswith(f"/documents/{first_id}/pages/1?")
        source.press("Enter")
        expect(page.get_by_alt_text("Original PDF page 1")).to_be_visible()
        expect(page.locator("mark")).to_contain_text("cobalt blue")
        page.keyboard.press("Escape")
        expect(source).to_be_focused()
        page.reload()
        expect(turn).to_be_visible()
        assert not errors, errors
    return path


def mobile_workspace(browser: Browser, origin: str, source: str) -> None:
    with browser.new_context(
        viewport={"width": 390, "height": 844},
        is_mobile=True,
        has_touch=True,
        color_scheme="dark",
    ) as context:
        context.grant_permissions(["clipboard-read", "clipboard-write"], origin=origin)
        page = context.new_page()
        page.goto(origin + source)
        expect(page.get_by_alt_text("Original PDF page 1")).to_be_visible()
        page.reload()
        expect(page.locator("mark")).to_contain_text("cobalt blue")
        page.goto(origin)
        theme = page.get_by_role("combobox", name="Theme")
        expect(theme).to_have_value("system")
        theme.select_option("light")
        page.reload()
        expect(theme).to_have_value("light")
        expect(page.locator("html")).to_have_attribute("data-theme", "light")
        theme.select_option("dark")
        expect(page.locator("html")).to_have_attribute("data-theme", "dark")

        sidebar = page.get_by_role("button", name="Open sidebar")
        sidebar.press("Enter")
        drawer = page.get_by_role("dialog", name="Workspace")
        expect(drawer.get_by_role("button", name="Close sidebar")).to_be_focused()
        drawer.get_by_role("link", name="General chat").click()
        expect(drawer).not_to_be_visible()

        reply = "## Equipment\n\n| Part | Quantity |\n| --- | --- |\n| Meter | 1 |\n\n```text\nrelease fixture\n```"
        events = [{"type": "delta", "text": reply}, {"type": "done"}]
        page.route(
            "**/api/chat",
            lambda route: stream(route, events),
        )
        turn = ask(page, "Show the equipment table")
        expect(turn.get_by_role("table")).to_be_visible()
        expect(turn.get_by_role("cell", name="Meter")).to_be_visible()
        turn.get_by_role("button", name="Copy answer Markdown").click()
        expect(turn.get_by_text("Answer Markdown copied.")).to_be_visible()
        copied = page.evaluate("navigator.clipboard.readText()")
        assert copied.replace("\r\n", "\n") == reply
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def stream(route, events: list[dict]) -> None:
    route.fulfill(
        content_type="application/x-ndjson",
        body="".join(json.dumps(event) + "\n" for event in events),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", default="http://127.0.0.1:3000")
    parser.add_argument(
        "--channel", default="chrome", help="Use 'bundled' for Playwright Chromium."
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Send the scoped answer request to the local model.",
    )
    args = parser.parse_args()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            channel=None if args.channel == "bundled" else args.channel
        )
        records: list[str] = []
        try:
            source = workspace(browser, args.origin, records, live=args.live)
            mode = "live" if args.live else "controlled-stream"
            print(
                f"Desktop upload, reader navigation, Activity failure, and {mode} scoped citation passed.",
                flush=True,
            )
            mobile_workspace(browser, args.origin, source)
            print(
                "Mobile source reload, themes, navigation, Markdown, and copy passed.",
                flush=True,
            )
        finally:
            client = playwright.request.new_context(base_url=args.origin)
            for document_id in records:
                result = client.delete(f"/api/documents/{document_id}")
                if result.status not in {202, 404}:
                    print(
                        f"Cleanup request for {document_id} returned HTTP {result.status}."
                    )
            client.dispose()
            browser.close()


if __name__ == "__main__":
    main()
