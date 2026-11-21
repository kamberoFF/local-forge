import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path
from threading import Lock
from uuid import UUID

from pydantic import BaseModel, TypeAdapter, ValidationError

from document_models import (
    ExtractedDocument,
    PdfErrorCode,
    PdfExtractionError,
    PdfLimits,
)

_COMMAND = (sys.executable, "-m", "pdf_runner")
_WORKING_DIR = Path(__file__).resolve().parent
_RESULT = TypeAdapter(ExtractedDocument | PdfErrorCode)
_extraction_slot = Lock()


class PdfRunnerUnavailable(Exception):
    pass


class PdfRunnerError(Exception):
    pass


class _Request(BaseModel):
    document_id: UUID
    filename: str | None
    limits: PdfLimits


def run_pdf_extraction(
    data: bytes,
    *,
    document_id: UUID,
    filename: str | None,
    limits: PdfLimits,
    timeout_seconds: float,
) -> ExtractedDocument:
    if not _extraction_slot.acquire(blocking=False):
        raise PdfRunnerUnavailable("PDF extraction is busy. Try again shortly.")

    try:
        request = _Request(document_id=document_id, filename=filename, limits=limits)
        result = subprocess.run(
            _COMMAND,
            cwd=_WORKING_DIR,
            input=request.model_dump_json().encode("utf-8") + b"\n" + data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=timeout_seconds,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        outcome = _RESULT.validate_json(result.stdout)
    except subprocess.TimeoutExpired as exc:
        raise PdfRunnerUnavailable("PDF extraction timed out.") from exc
    except (subprocess.CalledProcessError, OSError, ValidationError) as exc:
        raise PdfRunnerError("PDF extraction failed.") from exc
    finally:
        _extraction_slot.release()

    if isinstance(outcome, PdfErrorCode):
        raise PdfExtractionError(outcome)
    return outcome


def _main() -> None:
    request = _Request.model_validate_json(sys.stdin.buffer.readline())
    data = sys.stdin.buffer.read(request.limits.max_upload_bytes + 1)
    # Keep parser messages out of the result stream.
    with redirect_stdout(sys.stderr):
        from pdf_extraction import extract_pdf

        try:
            outcome = extract_pdf(
                data,
                document_id=request.document_id,
                filename=request.filename,
                limits=request.limits,
            )
        except PdfExtractionError as exc:
            outcome = exc.code

    sys.stdout.buffer.write(_RESULT.dump_json(outcome))


if __name__ == "__main__":
    _main()
