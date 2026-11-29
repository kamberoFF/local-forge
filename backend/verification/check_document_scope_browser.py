import argparse
import json
import re
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from verification.check_retrieval_browser import assert_passage_pixels
from verification.check_workspace_browser import ask, fixture

ALL = "All indexed PDFs"
SELECTED = "1 selected PDF"
LEGACY_QUESTION = "What is the RZK-907 inspection interval?"


def scope_button(page, label):
    return page.get_by_role("button", name=f"PDF scope, {label}", exact=True)


def open_picker(page, trigger):
    trigger.press("Enter")
    picker = page.get_by_role("dialog", name="Choose PDFs to ask")
    expect(picker.get_by_role("heading")).to_be_focused()
    return picker


def select_pdf(page, picker, filename):
    option = picker.get_by_role("checkbox", name=filename, exact=True)
    expect(option).to_be_visible()
    for checked in picker.get_by_role("checkbox", checked=True).all():
        checked.press("Space")
    option.press("Space")
    expect(option).to_be_checked()
    picker.get_by_role("button", name="Use selected PDFs").press("Enter")
    expect(picker).not_to_be_visible()
    expect(scope_button(page, SELECTED)).to_be_focused()


def wait_ready(context, app, document_ids):
    deadline = monotonic() + 90
    while monotonic() < deadline:
        result = context.request.get(f"{app}/api/documents")
        assert result.ok, result.status
        ready = {
            row["document_id"]
            for row in result.json()["items"]
            if row["index"] is not None and row["index"]["status"] == "ready"
        }
        if set(document_ids) <= ready:
            return
        sleep(0.25)
    raise AssertionError(f"Fixture PDFs did not become searchable: {document_ids}")


def deleted(context, endpoint):
    response = context.request.delete(endpoint)
    assert response.status in (202, 204), response.status
    deadline = monotonic() + 60
    while monotonic() < deadline:
        status = context.request.get(f"{endpoint}/deletion")
        if status.status == 204:
            return
        assert status.status == 200, status.status
        sleep(0.25)
    raise AssertionError(f"Original PDF cleanup did not complete: {endpoint}")


def scope_label(turn, filename):
    expect(turn.get_by_text(f"PDF scope · {filename}", exact=True)).to_be_visible()


def verify_answer(turn, filename, source_id, days):
    expect(turn.get_by_text("Answer complete.", exact=True)).to_be_visible(
        timeout=90_000
    )
    result = turn.get_by_role("region", name="Answer")
    expect(result).to_contain_text(re.compile(rf"\b{days}(?:\s+|-)days?\b", re.I))
    citations = result.get_by_role("link").all()
    assert citations
    for citation in citations:
        expect(citation).to_have_attribute(
            "href", re.compile(rf"^/documents/{source_id}/pages/1\?start=\d+&end=\d+$")
        )
    scope_label(turn, filename)
    return result, citations[0]


def open_highlight(page, citation, filename, document_id, pdf, passage, mobile):
    preview = re.compile(rf"/api/documents/{document_id}/pages/1/preview\?")
    with page.expect_response(lambda response: preview.search(response.url)) as raster:
        citation.press("Enter")
    source = page.get_by_role("region", name=f"{filename} · Page 1")
    heading = source.get_by_role("heading", level=2)
    expect(heading).to_be_focused()
    expect(source.get_by_role("img")).to_be_visible()
    expect(source.locator("mark")).to_have_text(passage)
    transcript = page.get_by_role("region", name="Conversation transcript")
    if mobile:
        expect(transcript).not_to_be_visible()
    else:
        expect(transcript).to_be_visible()
        assert source.bounding_box()["x"] >= (
            transcript.bounding_box()["x"] + transcript.bounding_box()["width"]
        )
    pixels = assert_passage_pixels(raster.value, pdf, 1, passage)
    heading.press("Escape")
    expect(citation).to_be_focused()
    return pixels


def ask_endpoint(url):
    return url.endswith("/api/documents/ask")


def journey(context, app, manifest, width, height, mobile):
    code = f"LF-{uuid4().hex[:6].upper()}"
    first_name = f"Field office {code}.pdf"
    second_name = f"Service office {code}.pdf"
    first_passage = f"The {code} field meter inspection interval is every 73 days."
    second_passage = f"The {code} field meter inspection interval is every 29 days."
    first_pdf, second_pdf = fixture(first_passage), fixture(second_passage)
    first_question = f"What is the {code} field meter inspection interval?"
    follow_up = "How often is it inspected?"
    changed_question = f"How often should staff check the {code} field meter?"
    stale_question = (
        f"How many days pass between inspections of the {code} field meter?"
    )
    base = f"{app}/api/documents"
    page = context.new_page()
    browser_errors = []
    requests = []
    page.on("pageerror", lambda error: browser_errors.append(str(error)))
    page.on(
        "request",
        lambda request: (
            requests.append(request.post_data_json)
            if ask_endpoint(request.url)
            else None
        ),
    )
    endpoints = []
    try:
        for filename, pdf in ((first_name, first_pdf), (second_name, second_pdf)):
            uploaded = context.request.post(
                base,
                multipart={
                    "file": {
                        "name": filename,
                        "mimeType": "application/pdf",
                        "buffer": pdf,
                    }
                },
            )
            assert uploaded.status == 202, uploaded.status
            endpoints.append(f"{base}/{uploaded.json()['document_id']}")
        first_id, second_id = (url.rsplit("/", 1)[-1] for url in endpoints)
        wait_ready(context, app, (first_id, second_id))
        page.goto(f"{app}/ask")
        trigger = scope_button(page, ALL)
        expect(trigger).to_be_enabled()
        select_pdf(page, open_picker(page, trigger), first_name)
        trigger = scope_button(page, SELECTED)
        picker = open_picker(page, trigger)
        expect(
            picker.get_by_role("checkbox", name=first_name, exact=True)
        ).to_be_checked()
        page.keyboard.press("Escape")
        expect(trigger).to_be_focused()

        first = ask(page, first_question)
        answer, _ = verify_answer(first, first_name, first_id, 73)
        first_text = answer.locator("p").all_text_contents()
        expected_first = {"question": first_question, "document_ids": [first_id]}
        assert requests[-1] == expected_first, requests[-1]

        # Fail one attempt at the browser boundary to make an older retryable turn.
        page.route("**/api/documents/ask", lambda route: route.abort(), times=1)
        older = ask(page, follow_up)
        expect(older.get_by_role("button", name="Retry", exact=True)).to_be_visible()
        scope_label(older, first_name)
        first_follow_up = {
            "question": follow_up,
            "document_ids": [first_id],
            "history": [
                {"role": "user", "content": first_question},
                {"role": "assistant", "content": "\n\n".join(first_text)},
            ],
        }
        assert requests[-1] == first_follow_up, requests[-1]

        select_pdf(page, open_picker(page, trigger), second_name)
        changed = ask(page, changed_question)
        _, citation = verify_answer(changed, second_name, second_id, 29)
        assert requests[-1] == {
            "question": changed_question,
            "document_ids": [second_id],
        }, requests[-1]
        second_pixels = open_highlight(
            page, citation, second_name, second_id, second_pdf, second_passage, mobile
        )

        page.reload()
        expect(trigger).to_be_enabled()
        scope_label(first, first_name)
        scope_label(older, first_name)
        scope_label(changed, second_name)
        picker = open_picker(page, trigger)
        expect(
            picker.get_by_role("checkbox", name=second_name, exact=True)
        ).to_be_checked()
        page.keyboard.press("Escape")
        expect(trigger).to_be_focused()
        older.get_by_role("button", name="Retry", exact=True).press("Enter")
        _, citation = verify_answer(older, first_name, first_id, 73)
        first_pixels = open_highlight(
            page, citation, first_name, first_id, first_pdf, first_passage, mobile
        )
        assert requests[-1] == first_follow_up, requests[-1]
        expect(older).to_have_count(1)
        picker = open_picker(page, trigger)
        expect(
            picker.get_by_role("checkbox", name=second_name, exact=True)
        ).to_be_checked()

        select_pdf(page, picker, first_name)
        deleted(context, endpoints[0])
        endpoints.pop(0)
        stale_request = {"question": stale_question, "document_ids": [first_id]}
        with page.expect_response(
            lambda response: ask_endpoint(response.url)
        ) as stream:
            stale = ask(page, stale_question)
        expect(stale.get_by_role("alert")).to_have_text(
            "Your selected PDFs are unavailable."
        )
        scope_label(stale, first_name)
        assert requests[-1] == stale_request, requests[-1]
        progress_response = stream.value
        assert (
            progress_response.status == 200
            and progress_response.request.headers["x-answer-progress"] == "1"
        )
        progress = context.request.post(
            f"{base}/ask", data=stale_request, headers={"X-Answer-Progress": "1"}
        )
        assert progress.status == 200
        progress_events = [json.loads(line) for line in progress.text().splitlines()]
        assert progress_events[-1]["type"] == "error"
        assert progress_events[-1]["code"] == "scope_unavailable"
        legacy_conflict = context.request.post(f"{base}/ask", data=stale_request)
        assert (
            legacy_conflict.status == 409
            and legacy_conflict.json()["code"] == "scope_unavailable"
        )

        recovery = stale.get_by_role("button", name="Refresh library and choose PDFs")
        picker = open_picker(page, recovery)
        expect(
            picker.get_by_role("checkbox", name=second_name, exact=True)
        ).to_be_visible()
        ready = picker.get_by_role("group", name="Ready PDFs", exact=True)
        expect(
            ready.get_by_role("checkbox", name=first_name, exact=True)
        ).to_have_count(0)
        unlisted = picker.get_by_role(
            "group", name="Selected PDFs outside the ready list"
        )
        expect(
            unlisted.get_by_role("checkbox", name=first_name, exact=True)
        ).to_be_checked()
        expect(picker.get_by_role("button", name="Use selected PDFs")).to_be_disabled()
        picker.get_by_role("button", name="Use all indexed PDFs", exact=True).press(
            "Enter"
        )
        expect(picker).not_to_be_visible()
        expect(recovery).to_be_focused()
        expect(scope_button(page, ALL)).to_be_enabled()
        scope_label(stale, first_name)
        expect(stale.get_by_role("alert")).to_be_visible()

        legacy = ask(page, LEGACY_QUESTION)
        expect(legacy.get_by_text("Answer complete.", exact=True)).to_be_visible(
            timeout=90_000
        )
        legacy_answer = legacy.get_by_role("region", name="Answer")
        expect(legacy_answer).to_contain_text(re.compile(r"\b73 days\b", re.I))
        archive = manifest["Archive handbook.pdf"]["id"]
        expect(
            legacy_answer.get_by_role("link", name="[1] Archive handbook.pdf · Page 1")
        ).to_have_attribute("href", re.compile(rf"^/documents/{archive}/pages/1\?"))
        scope_label(legacy, ALL)
        assert requests[-1] == {"question": LEGACY_QUESTION}, requests[-1]
        legacy_response = context.request.post(f"{base}/ask", data=requests[-1])
        assert legacy_response.status == 200
        legacy_events = [
            json.loads(line) for line in legacy_response.text().splitlines()
        ]
        assert legacy_events[-1] == {"type": "done", "outcome": "answered"}
        assert any(
            citation["document_id"] == archive and citation["page_number"] == 1
            for event in legacy_events
            for citation in event.get("citations", [])
        )
        assert not browser_errors, browser_errors
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        return {
            "viewport": [width, height],
            "mobile": mobile,
            "selected_sources": [
                {
                    "id": first_id,
                    "filename": first_name,
                    "passage": first_passage,
                    "marked_pixels_per_line": first_pixels,
                },
                {
                    "id": second_id,
                    "filename": second_name,
                    "passage": second_passage,
                    "marked_pixels_per_line": second_pixels,
                },
            ],
            "browser_ask_requests": requests,
            "saved_scope_restored": True,
            "retry_in_place": True,
            "unavailable_progress": {
                "status": progress.status,
                "terminal": progress_events[-1],
            },
            "unavailable_without_progress": {
                "status": legacy_conflict.status,
                "body": legacy_conflict.json(),
            },
            "recovered_to_all_indexed_pdfs": True,
            "legacy_status": legacy_response.status,
            "legacy_events": legacy_events,
            "fixture_originals_removed": True,
            "page_errors": browser_errors,
        }
    finally:
        for endpoint in endpoints:
            deleted(context, endpoint)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", type=Path)
    parser.add_argument("results", type=Path)
    parser.add_argument("--app", default="http://127.0.0.1:13076")
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    with (
        args.results.open("x", encoding="utf-8") as output,
        sync_playwright() as playwright,
    ):
        browser = playwright.chromium.launch(channel="chrome")
        for width, height, mobile in ((1440, 900, False), (390, 844, True)):
            with browser.new_context(
                viewport={"width": width, "height": height},
                is_mobile=mobile,
                has_touch=mobile,
            ) as context:
                row = {
                    "chrome": browser.version,
                    **journey(context, args.app, manifest, width, height, mobile),
                }
                output.write(json.dumps(row, ensure_ascii=False) + "\n")
                output.flush()
                print(f"{width}x{height}: browser journey passed", flush=True)
        browser.close()


if __name__ == "__main__":
    main()
