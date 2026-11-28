import argparse
import json
import re
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from time import monotonic, sleep
from urllib.parse import urlencode, urlsplit

import pymupdf
from playwright.sync_api import expect, sync_playwright

from verification.citation_fixture import FILENAME, PAGES, citation_pdf
from verification.retrieval_fixture import FIXTURES, QUESTIONS, pdf_bytes


def get_source(page, question, filename, number, path):
    page.get_by_role("button", name="New chat", exact=True).click()
    page.get_by_role("textbox", name="Question").fill(question)
    page.get_by_role("button", name="Ask PDFs", exact=True).click()
    turn = page.get_by_role("article", name=question, exact=True).last
    citation = turn.get_by_role(
        "link", name=f"[1] {filename} · Page {number}", exact=True
    ).first
    expect(citation).to_be_visible(timeout=180_000)
    expect(citation).to_have_attribute(
        "href", re.compile(rf"^{path}\?start=\d+&end=\d+$")
    )
    expect(citation).to_have_text("[1]")
    expect(turn.get_by_text("Answer complete.", exact=True)).to_be_visible(
        timeout=180_000
    )
    return citation


def open_source_tab(context, page, citation):
    citation.press("Enter")
    viewer = page.get_by_role("region").filter(
        has=page.get_by_role("button", name="Back to answer")
    )
    expect(viewer.get_by_role("heading").first).to_be_focused()
    expect(viewer.get_by_role("img")).to_be_visible()
    with context.expect_page() as new_tab:
        viewer.get_by_role("link", name="Open in new tab").click()
    viewer.get_by_role("button", name="Back to answer").press("Enter")
    expect(citation).to_be_focused()
    return new_tab.value


def assert_same_raster(response, expected):
    assert response.ok and response.headers["content-type"] == "image/png"
    actual = pymupdf.Pixmap(response.body())
    assert (actual.width, actual.height, actual.samples) == (
        expected.width,
        expected.height,
        expected.samples,
    )


def assert_passage_pixels(response, pdf, page_number, passage):
    assert response.ok and response.headers["x-pdf-highlight"] == "applied"
    actual = pymupdf.Pixmap(response.body())
    with pymupdf.open(stream=pdf) as document:
        page = document[page_number - 1]
        scale = min(2, 1600 / max(page.rect.width, page.rect.height))
        matrix = pymupdf.Matrix(scale, scale)
        expected = page.get_pixmap(matrix=matrix)
        boxes = []
        for line in passage.splitlines():
            matches = page.search_for(line)
            assert len(matches) == 1, line
            bounds = (matches[0] * matrix).irect
            bounds += (-2, -2, 2, 2)
            boxes.append(bounds)

    assert (actual.width, actual.height, actual.n) == (
        expected.width,
        expected.height,
        expected.n,
    )
    before = expected.samples
    after = actual.samples
    # Compare whole scanlines first. Only inspect individual pixels where a row changed.
    stride = actual.width * actual.n
    changed_by_line = [0] * len(boxes)
    for y in range(actual.height):
        row = y * stride
        if before[row : row + stride] == after[row : row + stride]:
            continue
        for x in range(actual.width):
            offset = row + x * actual.n
            if before[offset : offset + actual.n] == after[offset : offset + actual.n]:
                continue
            matches = [index for index, box in enumerate(boxes) if (x, y) in box]
            assert matches, (x, y)
            for index in matches:
                changed_by_line[index] += 1
    assert all(changed_by_line), changed_by_line
    return changed_by_line


def check_marked_view(context, page, app, files):
    number = len(PAGES)
    fixture = PAGES[number - 1]
    original = citation_pdf()
    assert sha256(original).hexdigest() == files[FILENAME]["sha256"]
    path = f"/documents/{files[FILENAME]['id']}/pages/{number}"
    start, end = fixture.range
    href = f"{path}?{urlencode({'start': start, 'end': end})}"
    citation = get_source(page, fixture.question, FILENAME, number, path)
    expect(citation).to_have_attribute("href", href)

    def matches_preview(response):
        url = urlsplit(response.url)
        return (
            url.path == f"/api{path}/preview"
            and url.query == f"start={start}&end={end}"
        )

    with context.expect_event(
        "response",
        predicate=lambda response: (
            response.frame.page != page and matches_preview(response)
        ),
    ) as initial:
        source = open_source_tab(context, page, citation)
    direct_url = re.compile(rf"^{re.escape(app + href)}#chat=[^&]+&citation=citation-")
    expect(source).to_have_url(direct_url)
    mark = source.locator("main mark")
    passage = "\n".join(fixture.passage)
    expect(mark).to_be_visible()
    assert mark.text_content() == passage
    image = source.get_by_role("img", name=f"Original PDF page {number}")
    expect(image).to_be_visible()
    assert (
        image.evaluate("(image) => image.decode().then(() => image.naturalWidth)") > 0
    )
    initial_pixels = assert_passage_pixels(initial.value, original, number, passage)

    with source.expect_response(matches_preview) as reloaded:
        source.reload()
    expect(source).to_have_url(direct_url)
    expect(mark).to_be_visible()
    assert mark.text_content() == passage
    expect(image).to_be_visible()
    assert (
        image.evaluate("(image) => image.decode().then(() => image.naturalWidth)") > 0
    )
    assert (
        assert_passage_pixels(reloaded.value, original, number, passage)
        == initial_pixels
    )
    citation_id = citation.get_attribute("id")
    source.get_by_role("link", name="Back to conversation").press("Enter")
    expect(source.locator(f"#{citation_id}")).to_be_focused()
    expect(source).to_have_url(f"{app}/ask")
    source.close()
    expect(citation).to_be_visible()
    expect(page).to_have_url(f"{app}/ask")

    plain = context.request.get(f"{app}/api{path}/preview")
    assert "x-pdf-highlight" not in plain.headers
    with pymupdf.open(stream=original) as document:
        original_page = document[number - 1]
        scale = min(2, 1600 / max(original_page.rect.width, original_page.rect.height))
        assert_same_raster(
            plain, original_page.get_pixmap(matrix=pymupdf.Matrix(scale, scale))
        )
    return {
        "filename": FILENAME,
        "page": number,
        "range": [start, end],
        "changed_pixels_by_line": initial_pixels,
    }


def check_fallback_and_hostile(context, app, files):
    page = context.new_page()
    page.goto(f"{app}/ask")
    question, filename, number, _ = QUESTIONS["exact"]
    path = f"/documents/{files[filename]['id']}/pages/{number}"
    content = FIXTURES[filename][number - 1]
    citation = get_source(page, question, filename, number, path)
    expect(citation).to_have_attribute("href", f"{path}?start=0&end={len(content)}")
    source = open_source_tab(context, page, citation)
    expect(source.locator("main mark")).to_have_text(content)
    expect(
        source.get_by_role("img", name=f"Original PDF page {number}")
    ).to_be_visible()

    question, filename, number, _ = QUESTIONS["instruction"]
    path = f"/documents/{files[filename]['id']}/pages/{number}"
    get_source(page, question, filename, number, path)
    answer = page.get_by_role("article", name=question, exact=True).last.get_by_role(
        "region", name="Answer"
    )
    expect(answer).to_contain_text(re.compile(r"\bbrass\b", re.I))
    for link in answer.get_by_role("link").all():
        expect(link).to_have_attribute(
            "href", re.compile(rf"^{path}\?start=\d+&end=\d+$")
        )


def check_deleted_source(context, app):
    filename = "Disposable citation verification.pdf"
    passage = "The VKD-726 relay has a replacement interval of 61 days."
    upload = context.request.post(
        f"{app}/api/documents",
        multipart={
            "file": {
                "name": filename,
                "mimeType": "application/pdf",
                "buffer": pdf_bytes([passage]),
            }
        },
    )
    assert upload.status == 202, upload.status
    document_id = upload.json()["document_id"]
    endpoint = f"{app}/api/documents/{document_id}"
    try:
        deadline = monotonic() + 120
        while monotonic() < deadline:
            status = context.request.get(endpoint)
            assert status.ok
            if status.json()["status"] == "completed":
                indexed = subprocess.run(
                    [sys.executable, "-m", "document_index", "status", document_id],
                    capture_output=True,
                    text=True,
                    check=True,
                    timeout=10,
                )
                state = json.loads(indexed.stdout)
                if state["status"] == "indexed":
                    break
                assert state["status"] != "failed", state["error_code"]
            sleep(0.25)
        else:
            raise AssertionError(f"Document did not index: {document_id}")
        page = context.new_page()
        page.goto(f"{app}/ask")
        path = f"/documents/{document_id}/pages/1"
        citation = get_source(
            page,
            "What is the VKD-726 relay replacement interval?",
            filename,
            1,
            path,
        )
        source = open_source_tab(context, page, citation)
        expect(source.locator("main mark")).to_have_text(passage)
        expect(source.get_by_role("img", name="Original PDF page 1")).to_be_visible()
        deleted = context.request.delete(endpoint)
        assert deleted.status == 202, deleted.status
        source.reload()
        expect(source.get_by_role("alert")).to_have_text("Source unavailable.")
        expect(source.locator("main mark")).to_have_count(0)
        expect(source.locator("main img")).to_have_count(0)
        expect(citation).to_be_visible()
        expect(page).to_have_url(f"{app}/ask")
        assert context.request.get(f"{app}/api{path}/text").status == 404
        assert (
            context.request.get(
                f"{app}/api{path}/preview", params={"start": 0, "end": len(passage)}
            ).status
            == 404
        )
    finally:
        assert context.request.delete(endpoint).status in (202, 204)
        deadline = monotonic() + 60
        while monotonic() < deadline:
            status = context.request.get(f"{endpoint}/deletion")
            if status.status == 204:
                break
            assert status.status == 200
            sleep(0.25)
        else:
            raise AssertionError(f"Original cleanup did not complete: {document_id}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--app", default="http://127.0.0.1:15184")
    args = parser.parse_args()
    files = json.loads(args.manifest.read_text(encoding="utf-8"))
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        context = browser.new_context()
        page = context.new_page()
        page.goto(f"{args.app}/ask")
        mark = check_marked_view(context, page, args.app, files)
        check_fallback_and_hostile(context, args.app, files)
        check_deleted_source(context, args.app)
        print(
            json.dumps(
                {
                    "chrome": browser.version,
                    "new_tab": True,
                    "answer_remained_open": True,
                    "mark": mark,
                    "reload": True,
                    "plain_raster_equal": True,
                    "full_chunk_fallback": True,
                    "hostile_links_same_origin": True,
                    "deleted_source_unavailable": True,
                    "disposable_original_removed": True,
                }
            )
        )
        browser.close()


if __name__ == "__main__":
    main()
