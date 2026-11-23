import argparse
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import pymupdf
from playwright.sync_api import expect, sync_playwright

from verification.measure_retrieval import expected_raster
from verification.retrieval_fixture import QUESTIONS


def get_source(page, files, key):
    question, filename, number, _ = QUESTIONS[key]
    document_id = files[filename]["id"]
    page.get_by_role("textbox", name="Question").fill(question)
    page.get_by_role("button", name="Ask documents", exact=True).click()
    href = f"/documents/{document_id}/pages/{number}"
    citation = (
        page.get_by_role("region", name="Answer").locator(f'a[href="{href}"]').first
    )
    expect(citation).to_be_visible(timeout=180_000)
    expect(page.get_by_text("Answer complete.", exact=True)).to_be_visible(
        timeout=180_000
    )
    return citation, href, filename, number


def check_pixels(response, files, filename, number):
    assert response.ok and response.headers["content-type"] == "image/png"
    raster = pymupdf.Pixmap(response.body())
    expected = expected_raster(files, filename, number)
    assert (raster.width, raster.height, raster.samples) == (
        expected.width,
        expected.height,
        expected.samples,
    )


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
        citation, href, filename, number = get_source(page, files, "exact")
        endpoint = f"/api{href}/preview"

        def matches_preview(response):
            return urlsplit(response.url).path == endpoint

        with context.expect_event("response", predicate=matches_preview) as initial:
            with context.expect_page() as new_tab:
                citation.click()
            source = new_tab.value
        expect(source).to_have_url(f"{args.app}{href}")
        expect(source.locator("main img")).to_be_visible()
        expect(source.locator("main img")).to_have_attribute(
            "alt", re.compile(rf"page {number}\b", re.I)
        )
        check_pixels(initial.value, files, filename, number)
        with source.expect_response(matches_preview) as reloaded:
            source.reload()
        check_pixels(reloaded.value, files, filename, number)
        expect(citation).to_be_visible()
        expect(page).to_have_url(f"{args.app}/ask")

        unavailable = context.new_page()
        unavailable.goto(f"{args.app}{href.rsplit('/', 1)[0]}/99")
        expect(unavailable.get_by_role("alert")).to_be_visible()

        hostile = context.new_page()
        hostile.goto(f"{args.app}/ask")
        _, hostile_href, _, _ = get_source(hostile, files, "instruction")
        expect(hostile.get_by_role("region", name="Answer")).to_contain_text(
            re.compile(r"\bbrass\b", re.I)
        )
        answer_links = hostile.get_by_role("region", name="Answer").get_by_role("link")
        for link in answer_links.all():
            expect(link).to_have_attribute("href", hostile_href)
        assert context.pages == [page, source, unavailable, hostile]
        print(
            f"Chromium {browser.version}: new tab, exact raster, reload, original answer, unavailable preview, and hostile link checked."
        )
        browser.close()


if __name__ == "__main__":
    main()
