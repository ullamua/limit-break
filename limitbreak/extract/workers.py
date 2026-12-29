"""PDF, image and media readers.

OCR and transcription run in a child process with a time limit, so their memory use and
any crash stay outside the gateway. Install them with: pip install "limit-break[documents]"
"""

from __future__ import annotations

import importlib.util
import io
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from ..config import settings

TIME_LIMIT = 300


def _has(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


def _child(task: str, path: Path) -> str:
    try:
        done = subprocess.run([sys.executable, "-m", __name__, task, str(path)],
                              capture_output=True, text=True, timeout=TIME_LIMIT, check=False)
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"{task} took longer than {TIME_LIMIT} seconds") from error
    if done.returncode != 0:
        raise ValueError(f"{task} failed: {done.stderr.strip().splitlines()[-1:]}")
    return json.loads(done.stdout)["text"]


def _ocr_bytes(data: bytes, suffix: str) -> str:
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / f"input{suffix}"
        path.write_bytes(data)
        return _child("ocr", path)


def ocr_ready() -> bool:
    return (settings.enable_ocr and _has("pytesseract") and _has("PIL")
            and shutil.which("tesseract") is not None)


def read_pdf(body: bytes, content_type: str, url: str) -> dict:
    if not _has("pypdf"):
        return {"kind": "pdf", "metadata": {}, "content": {},
                "warnings": ["install limit-break[documents] to read PDFs"]}
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    warnings = []
    try:
        reader = PdfReader(io.BytesIO(body))
        total = len(reader.pages)
        pages = [(reader.pages[i].extract_text() or "").strip()
                 for i in range(min(total, settings.max_document_pages))]
        info = reader.metadata or {}
    except (PyPdfError, KeyError, TypeError) as error:
        raise ValueError(f"unreadable PDF: {error}") from error
    if total > len(pages):
        warnings.append(f"only the first {len(pages)} of {total} pages were read")

    if not any(pages) and pages:
        if ocr_ready() and shutil.which("pdftoppm"):
            with tempfile.TemporaryDirectory() as folder:
                source = Path(folder) / "scan.pdf"
                source.write_bytes(body)
                subprocess.run(["pdftoppm", "-r", "150", "-png", "-l", "20", str(source),
                                str(Path(folder) / "page")], check=True, timeout=TIME_LIMIT)
                pages = [_child("ocr", image) for image in sorted(Path(folder).glob("page*.png"))]
            warnings.append("text was recognised from scanned pages and may contain mistakes")
        else:
            warnings.append("no text layer, this looks like a scan (enable OCR to read it)")

    text = "\n\n".join(pages)
    return {
        "kind": "pdf",
        "metadata": {"title": str(info.get("/Title") or "") or None,
                     "author": str(info.get("/Author") or "") or None, "pages": total},
        "content": {"pages": pages, "text": text, "word_count": len(text.split())},
        "warnings": warnings,
    }


def read_image(body: bytes, content_type: str, url: str) -> dict:
    if not _has("PIL"):
        return {"kind": "image", "metadata": {}, "content": {},
                "warnings": ["install limit-break[documents] to read images"]}
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(io.BytesIO(body)) as image:
            width, height, form = image.width, image.height, image.format
    except (UnidentifiedImageError, Image.DecompressionBombError) as error:
        raise ValueError(f"unreadable image: {error}") from error
    result = {"kind": "image", "metadata": {"width": width, "height": height, "format": form},
              "content": {}, "warnings": []}
    if width * height > settings.max_image_pixels:
        result["warnings"].append("too many pixels for OCR")
    elif ocr_ready():
        result["content"]["text"] = _ocr_bytes(body, ".img")
    else:
        result["warnings"].append("OCR is off (set LIMITBREAK_ENABLE_OCR=true)")
    return result


def read_media(body: bytes, content_type: str, url: str) -> dict:
    result: dict = {"kind": "media", "metadata": {}, "content": {}, "warnings": []}
    if body[:7] == b"#EXTM3U" or "mpegurl" in content_type:
        result["warnings"].append("playlists are not followed")
        return result
    if not shutil.which("ffprobe"):
        result["warnings"].append("install ffmpeg to read media details")
        return result
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "input.media"
        path.write_bytes(body)
        # Only the local file may be opened: media can contain links to other places.
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-print_format", "json",
             "-show_format", "-show_streams", str(path)],
            capture_output=True, text=True, timeout=60, check=False,
        )
        if probe.returncode != 0:
            raise ValueError("ffprobe could not read the file")
        data = json.loads(probe.stdout)
        form = data.get("format") or {}
        duration = float(form.get("duration") or 0)
        result["metadata"] = {
            "format": form.get("format_name"), "seconds": duration,
            "tags": form.get("tags") or {},
            "streams": [{k: s.get(k) for k in ("codec_type", "codec_name", "width", "height")}
                        for s in data.get("streams", [])],
        }
        if not settings.enable_transcription or not _has("faster_whisper"):
            result["warnings"].append("transcription is off or faster-whisper is not installed")
        elif duration > settings.max_media_seconds:
            result["warnings"].append("too long to transcribe")
        else:
            result["content"]["transcript"] = _child("transcribe", path)
    return result


def _main(task: str, path: str) -> None:
    if task == "ocr":
        import pytesseract
        from PIL import Image

        with Image.open(path) as image:
            text = pytesseract.image_to_string(image)
    else:
        from faster_whisper import WhisperModel

        model = WhisperModel(settings.transcription_model, device="auto", compute_type="int8")
        segments, _ = model.transcribe(path)
        text = " ".join(segment.text.strip() for segment in segments)
    print(json.dumps({"text": text.strip()}))


if __name__ == "__main__":
    _main(sys.argv[1], sys.argv[2])
