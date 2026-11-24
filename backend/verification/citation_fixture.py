import argparse
from dataclasses import dataclass
from pathlib import Path

import pymupdf

from verification.retrieval_fixture import pdf_bytes, publish_fixtures

FILENAME = "Citation range field notes.pdf"
_ASTRAL_CHARACTER = "🚀"
_ASTRAL_PLACEHOLDER = "◆"


@dataclass(frozen=True, slots=True)
class CitationPage:
    key: str
    question: str
    before: tuple[str, ...]
    passage: tuple[str, ...]
    after: tuple[str, ...]

    @property
    def lines(self) -> list[str]:
        return [*self.before, *self.passage, *self.after]

    @property
    def range(self) -> tuple[int, int]:
        start = sum(len(line) + 1 for line in self.before)
        return start, start + len("\n".join(self.passage))


PAGES = (
    CitationPage(
        "identifier",
        "What is the calibration interval for the HXQ-612 flow meter?",
        ("The HXQ-610 flow meter has a calibration interval of 12 days.",),
        ("The HXQ-612 flow meter has a calibration interval of 47 days.",),
        ("The HXQ-612 flow meter has a cleaning interval of 83 days.",),
    ),
    CitationPage(
        "paraphrase",
        "What keeps juvenile puffins dry during transport to the clinic?",
        ("Juvenile puffins need a fish ration on arrival at the clinic.",),
        ("Line the carrier with a waterproof mat to keep juvenile puffins dry.",),
        ("Use a cotton towel to keep juvenile puffins warm after their exam.",),
    ),
    CitationPage(
        "repeated",
        "Where should staff store the spare mica lamp after the night shift?",
        ("At dawn, store the spare mica lamp in cabinet Aster.",),
        ("After the night shift, store the spare mica lamp in cabinet Birch.",),
        ("At noon, store the spare mica lamp in cabinet Clover.",),
    ),
    CitationPage(
        "bulgarian",
        "Колко гнезда има кутията за сини печати?",
        ("Кутията за зелени печати има седем гнезда.",),
        ("Кутията за сини печати има пет гнезда.",),
        ("Кутията за сини печати има две дръжки.",),
    ),
    CitationPage(
        "line-wrap-and-astral",
        "What is the substitute gasket for the Cerulean pump flange?",
        ("🚀 Field notes for the Cerulean and Cobalt pumps.",),
        (
            "The substitute gasket for the Cerulean pump flange",
            "is a graphite sleeve, as approved by the workshop.",
        ),
        ("The substitute gasket for the Cobalt pump flange is a cork ring.",),
    ),
)
UNKNOWN = "Which spacecraft landed on Neptune in 1979?"


def citation_pdf() -> bytes:
    pages = [
        "\n".join(page.lines).replace(_ASTRAL_CHARACTER, _ASTRAL_PLACEHOLDER)
        for page in PAGES
    ]
    with pymupdf.open(stream=pdf_bytes(pages)) as pdf:
        # The bundled CJK font supports Cyrillic but lacks astral glyphs.
        # Give the drawn diamond a supplementary-plane Unicode extraction.
        font_xref = pdf[-1].get_fonts()[0][0]
        _, reference = pdf.xref_get_key(font_xref, "ToUnicode")
        cmap_xref = int(reference.split()[0])
        cmap = pdf.xref_stream(cmap_xref)
        cid = pymupdf.Font("cjk").has_glyph(ord(_ASTRAL_PLACEHOLDER))
        utf16 = _ASTRAL_CHARACTER.encode("utf-16-be").hex()
        mapping = f"1 beginbfchar\n<{cid:04x}> <{utf16}>\nendbfchar\n".encode()
        pdf.update_stream(cmap_xref, cmap.replace(b"endcmap", mapping + b"endcmap"))
        return pdf.tobytes(garbage=4, deflate=True, no_new_id=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("base_manifest", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--api", default="http://127.0.0.1:18084")
    args = parser.parse_args()
    base = args.base_manifest.resolve()
    if base == args.manifest.resolve():
        parser.error("Choose a separate output manifest for the augmented corpus")
    publish_fixtures(
        args.manifest, args.api, [(FILENAME, citation_pdf(), len(PAGES))], base
    )


if __name__ == "__main__":
    main()
