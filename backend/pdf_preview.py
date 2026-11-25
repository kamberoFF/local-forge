import subprocess
import sys
from contextlib import redirect_stdout
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from struct import unpack_from
from tempfile import TemporaryFile
from threading import Lock
from zlib import crc32, decompressobj
from zlib import error as ZlibError

from pdf_runner import PdfRunnerError, PdfRunnerUnavailable

_COMMAND = (sys.executable, "-m", "pdf_preview")
_WORKING_DIR = Path(__file__).resolve().parent
_MAX_RASTER_SIDE = 1_600
_MAX_PNG_BYTES = 8 * 1024 * 1024
# Limit the physical page to 200 inches per side after applying PDF UserUnit.
_MAX_PAGE_POINTS = 14_400
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_RGB8 = b"\x08\x02\0\0\0"
_preview_slot = Lock()


@dataclass(frozen=True)
class PdfPageHighlight:
    start: int
    end: int
    text_digest: str


@dataclass(frozen=True)
class PdfPreview:
    png: bytes
    highlight_applied: bool | None = None


def run_pdf_preview(
    data: bytes,
    *,
    page_number: int,
    max_upload_bytes: int,
    timeout_seconds: float,
    highlight: PdfPageHighlight | None = None,
) -> PdfPreview:
    if not _preview_slot.acquire(blocking=False):
        raise PdfRunnerUnavailable("PDF preview is busy.")

    try:
        args = (*_COMMAND, str(page_number), str(max_upload_bytes))
        if highlight is not None:
            args += (str(highlight.start), str(highlight.end), highlight.text_digest)

        with TemporaryFile() as output:
            subprocess.run(
                args,
                cwd=_WORKING_DIR,
                input=data,
                stdout=output,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=timeout_seconds,
                creationflags=subprocess.CREATE_NO_WINDOW
                if sys.platform == "win32"
                else 0,
            )
            output.seek(0)
            applied = None
            if highlight is not None:
                status = output.read(1)
                if status not in (b"+", b"-"):
                    raise PdfRunnerError("Invalid PDF preview highlight result.")
                applied = status == b"+"
            png = output.read(_MAX_PNG_BYTES + 1)
        if len(png) > _MAX_PNG_BYTES or not _is_preview_png(png):
            raise PdfRunnerError("Invalid PDF preview output.")
        return PdfPreview(png, applied)
    except subprocess.TimeoutExpired as exc:
        raise PdfRunnerUnavailable("PDF preview timed out.") from exc
    except (subprocess.CalledProcessError, OSError) as exc:
        raise PdfRunnerError("PDF preview failed.") from exc
    finally:
        _preview_slot.release()


def _is_preview_png(png: bytes) -> bool:
    if not png.startswith(_PNG_SIGNATURE):
        return False
    data = memoryview(png)
    offset = len(_PNG_SIGNATURE)
    compressed = bytearray()
    has_density = False
    while offset + 12 <= len(data):
        length, kind = unpack_from(">I4s", data, offset)
        content = offset + 8
        end = content + length
        if end + 4 > len(data):
            return False
        if crc32(data[offset + 4 : end]) != unpack_from(">I", data, end)[0]:
            return False
        if offset == len(_PNG_SIGNATURE):
            if kind != b"IHDR" or length != 13:
                return False
            width, height, settings = unpack_from(">II5s", data, content)
            if (
                not 0 < width <= _MAX_RASTER_SIDE
                or not 0 < height <= _MAX_RASTER_SIDE
                or settings != _PNG_RGB8
            ):
                return False
        elif kind == b"IDAT":
            compressed.extend(data[content:end])
        elif kind == b"IEND":
            return (
                length == 0
                and end + 4 == len(data)
                and _has_valid_scanlines(compressed, width, height)
            )
        elif kind == b"pHYs" and length == 9 and not has_density and not compressed:
            has_density = True
        else:
            return False
        offset = end + 4
    return False


def _has_valid_scanlines(compressed: bytearray, width: int, height: int) -> bool:
    stride = 3 * width + 1  # RGB samples and one filter byte per scanline.
    expected_size = stride * height
    inflater = decompressobj()
    try:
        scans = inflater.decompress(compressed, expected_size + 1)
    except ZlibError:
        return False
    return (
        len(scans) == expected_size
        and inflater.eof
        and not inflater.unused_data
        and all(filter_type <= 4 for filter_type in scans[::stride])
    )


def _render_page(
    data: bytes, page_number: int, highlight: PdfPageHighlight | None
) -> PdfPreview:
    import pymupdf

    if not data.startswith(b"%PDF-"):
        raise PdfRunnerError("Invalid original PDF.")
    with pymupdf.open(stream=data) as pdf:
        if not pdf.is_pdf or pdf.needs_pass or pdf.is_repaired:
            raise PdfRunnerError("Invalid original PDF.")
        if not 1 <= page_number <= pdf.page_count:
            raise PdfRunnerError("Original page is unavailable.")
        page = pdf.load_page(page_number - 1)
        bounds = page.rect
        longest_side = max(bounds.width, bounds.height)
        if (
            bounds.is_infinite
            or not all(isfinite(value) for value in bounds)
            or not 0 < min(bounds.width, bounds.height)
            or longest_side > _MAX_PAGE_POINTS
        ):
            raise PdfRunnerError("Invalid page geometry.")
        scale = min(2, _MAX_RASTER_SIDE / longest_side)
        matrix = pymupdf.Matrix(scale, scale)
        raster = (bounds * matrix).irect
        if not (
            0 < raster.width <= _MAX_RASTER_SIDE
            and 0 < raster.height <= _MAX_RASTER_SIDE
        ):
            raise PdfRunnerError("Invalid preview geometry.")
        applied = None
        if highlight is not None:
            from pdf_highlight import mark_pdf_page

            applied = mark_pdf_page(
                page,
                start=highlight.start,
                end=highlight.end,
                text_digest=highlight.text_digest,
            )
        png = page.get_pixmap(
            matrix=matrix, colorspace=pymupdf.csRGB, alpha=False
        ).tobytes("png")
        if len(png) > _MAX_PNG_BYTES:
            raise PdfRunnerError("PDF preview exceeds the output limit.")
        return PdfPreview(png, applied)


def _main() -> None:
    page_number, max_upload_bytes = map(int, sys.argv[1:3])
    highlight = None
    if sys.argv[3:]:
        start, end, text_digest = sys.argv[3:]
        highlight = PdfPageHighlight(int(start), int(end), text_digest)
    data = sys.stdin.buffer.read(max_upload_bytes + 1)
    if len(data) > max_upload_bytes:
        raise PdfRunnerError("Original PDF exceeds the input limit.")
    with redirect_stdout(sys.stderr):
        preview = _render_page(data, page_number, highlight)
    if preview.highlight_applied is not None:
        sys.stdout.buffer.write(b"+" if preview.highlight_applied else b"-")
    sys.stdout.buffer.write(preview.png)


if __name__ == "__main__":
    _main()
