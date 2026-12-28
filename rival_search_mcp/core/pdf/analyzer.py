"""
Comprehensive document analysis for multiple file types with OCR support.
Supports PDFs, Word docs, text files, images, and more.
No authentication required.

Parsing and OCR run in a worker thread. A thread cannot be stopped from
outside, so they check the caller's deadline between pages and images.
"""

import asyncio
import io
import math
import threading
import time
import zipfile
import zlib
from collections.abc import Iterator
from datetime import datetime
from functools import lru_cache
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from rival_search_mcp.core.fetch.public_fetch import fetch_public
from rival_search_mcp.logging.logger import logger

_IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"})

# A 600 dpi scan of a letter or A4 page is about 35 million pixels. Above this
# the decoded image alone takes too much of the host's memory.
MAX_IMAGE_PIXELS = 40_000_000
# The longer side of the image handed to the OCR engine.
OCR_MAX_SIDE = 2000
# The engine's text detector works on a copy no longer than this. Recognition
# still reads the lines at the resolution above. Detector memory grows with the
# square of it: about 450MB here, 1GB at 2000.
OCR_DETECT_SIDE = 1280
# One line or crop at a time: batching multiplies the peak memory.
_OCR_SETTINGS = {
    "Global.log_level": "warning",
    "Det.limit_type": "max",
    "Det.limit_side_len": OCR_DETECT_SIDE,
    "Rec.rec_batch_num": 1,
    "Cls.cls_batch_num": 1,
}
# A long thin strip is padded to this ratio, so that the engine does not have
# to stretch its short side into an enormous array.
OCR_MAX_ASPECT = 4
# White, or transparent, in each image mode the engine is handed.
_PADDING = {"RGB": (255, 255, 255), "RGBA": (0, 0, 0, 0), "L": 255, "LA": (0, 0), "I;16": 65535}

# One image at a time: each takes several hundred megabytes.
_ocr_lock = threading.Lock()


class DocumentError(Exception):
    """A document that cannot be analyzed. The message is shown to the client."""


class DocumentTooSlow(DocumentError):
    """The deadline passed before the document was read."""


def _check_deadline(deadline: float) -> None:
    if time.monotonic() >= deadline:
        raise DocumentTooSlow(
            "This document could not be read in time. Lower max_pages (for a PDF), "
            "or link to a smaller file."
        )


def _check_pixels(width: int, height: int) -> None:
    if width * height > MAX_IMAGE_PIXELS:
        raise DocumentError(
            f"This image is {width}x{height}, over the limit of {MAX_IMAGE_PIXELS:,} "
            "pixels. Use a smaller copy of it."
        )


@lru_cache(maxsize=1)
def _ocr_engine():
    """One engine for the process, built for the first image: importing it
    and loading its models takes seconds. The models ship in the package."""
    from rapidocr import RapidOCR

    return RapidOCR(params=_OCR_SETTINGS)


def _prepare_for_ocr(image: Any) -> Any:
    """A decoded copy of `image` no larger than the engine needs."""
    from PIL import Image, ImageOps

    # Scaling a palette or 1-bit image would drop pixels, so convert first.
    if image.mode == "1":
        image = image.convert("L")
    elif image.mode == "P":
        image = image.convert("RGBA" if "transparency" in image.info else "RGB")
    image.thumbnail((OCR_MAX_SIDE, OCR_MAX_SIDE))
    image = ImageOps.exif_transpose(image)
    if image.mode not in _PADDING:
        image = image.convert("RGB")

    width, height = image.size
    padded = (
        max(width, math.ceil(height / OCR_MAX_ASPECT)),
        max(height, math.ceil(width / OCR_MAX_ASPECT)),
    )
    if padded == image.size:
        return image
    canvas = Image.new(image.mode, padded, _PADDING[image.mode])
    canvas.paste(image, (0, 0))
    return canvas


def _image_text(image: Any, deadline: float) -> str:
    """The text in a PIL image, one recognised line per line."""
    try:
        prepared = _prepare_for_ocr(image)
    except (OSError, ValueError, SyntaxError) as e:
        raise DocumentError(
            f"Could not read this image ({type(e).__name__}). It may be damaged."
        ) from e

    with _ocr_lock:
        _check_deadline(deadline)
        # onnxruntime and OpenCV raise their own types, derived from Exception.
        try:
            engine = _ocr_engine()
        except Exception as e:
            logger.exception("OCR engine could not be loaded")
            raise DocumentError(
                "The OCR engine could not be loaded on this server, so text in images "
                "cannot be read here."
            ) from e
        try:
            result = engine(prepared)
        except Exception as e:
            logger.exception("Image OCR failed")
            raise DocumentError(
                f"OCR failed on this image ({type(e).__name__}). Try a PNG or JPEG copy."
            ) from e
    return "\n".join(result.txts or ())


def _drawn_images(
    reader: Any, content: Any, resources: Any, path: tuple[str, ...] = ()
) -> Iterator[tuple[list[str], Any]]:
    """(key for `page.images`, image object) for each picture that `content`
    draws, in drawing order.

    `page.images` alone also lists pictures the page never draws, which in a
    PDF with shared resources is every page's picture on every page.
    """
    from pypdf.generic import ContentStream

    xobjects = resources.get("/XObject")
    if xobjects is None:
        return
    xobjects = xobjects.get_object()
    for operands, operator in content.operations:
        if operator != b"Do":
            continue
        name = str(operands[0])
        if name not in xobjects:
            continue
        xobject = xobjects[name].get_object()
        subtype = xobject.get("/Subtype")
        if subtype == "/Image":
            yield [*path, name], xobject
        # A form can draw pictures of its own. The depth limit ends a form
        # that draws itself.
        elif subtype == "/Form" and "/Resources" in xobject and len(path) < 4:
            yield from _drawn_images(
                reader,
                ContentStream(xobject, reader),
                xobject["/Resources"].get_object(),
                (*path, name),
            )


class DocumentAnalyzer:
    """Analyze documents of multiple types by extracting text content with OCR.

    Supported formats:
    - PDF (.pdf) - text layer; pages without one are OCRed from their pictures
    - Word (.docx)
    - Text (.txt, .md)
    - Images (.jpg, .jpeg, .png, .gif, .webp) - with OCR
    - Any text-based format
    """

    def __init__(self):
        self.headers = {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
        }
        self.max_file_size = 50 * 1024 * 1024  # 50MB limit

    def _detect_document_type(self, url: str, content_type: str) -> str:
        """Detect the type from the extension of the URL's path and the
        content type. The query string says nothing about the file."""
        suffix = PurePosixPath(urlsplit(url).path).suffix.lower()
        mime = content_type.lower()

        if suffix == ".pdf" or "application/pdf" in mime:
            return "pdf"
        if suffix == ".docx" or "application/vnd.openxmlformats" in mime:
            return "docx"
        if suffix == ".doc" or "application/msword" in mime:
            return "doc"
        if suffix == ".txt" or "text/plain" in mime:
            return "txt"
        if suffix == ".md" or "text/markdown" in mime:
            return "markdown"
        if suffix in _IMAGE_SUFFIXES or "image/" in mime:
            return "image"
        return "unknown"

    async def analyze_document(
        self,
        url: str,
        max_pages: int = 10,
        extract_metadata: bool = True,
        deadline: float = math.inf,
    ) -> dict[str, Any]:
        """
        Download and analyze a document of any supported type.

        Args:
            url: URL of the document
            max_pages: Maximum pages to extract (default: 10, for PDFs)
            extract_metadata: Whether to extract document metadata
            deadline: `time.monotonic()` value after which parsing stops

        Returns:
            Dictionary with document content and metadata

        Raises:
            DocumentError: the server refused the download, no text could be
                read from the file or the deadline passed.
            BlockedDestination, ResponseTooLarge, FetchFailed: from the download.
        """
        logger.info(f"Downloading document from: {url}")
        # The size limit is enforced while downloading, so an oversized file
        # is dropped before it is held in memory.
        response = await fetch_public(
            url, headers=self.headers, timeout=60.0, max_bytes=self.max_file_size
        )
        if response.status_code >= 400:
            raise DocumentError(
                f"HTTP {response.status_code} downloading document. Check the URL, "
                "or use a link that does not need a login."
            )

        doc_type = self._detect_document_type(url, response.headers.get("content-type", ""))
        logger.info(f"Document type detected: {doc_type}")
        data = response.content

        if doc_type == "pdf":
            parse, options = self._analyze_pdf, (max_pages, extract_metadata, deadline)
        elif doc_type == "docx":
            parse, options = self._analyze_docx, (extract_metadata,)
        elif doc_type == "image":
            parse, options = self._analyze_image, (deadline,)
        else:
            kind = doc_type if doc_type in ("txt", "markdown") else "unknown"
            parse, options = self._analyze_text, (kind,)
        # Off the event loop, so that the caller's time limit can fire.
        result = await asyncio.to_thread(parse, data, url, *options)

        if not result["text"].strip():
            raise DocumentError(self._no_text_message(result))
        return result

    def _no_text_message(self, result: dict[str, Any]) -> str:
        if result["document_type"] == "pdf":
            message = (
                f"No text found in the first {result['pages_extracted']} of "
                f"{result['total_pages']} pages, neither as a text layer nor by OCR of the "
                "pictures on them. Raise max_pages if the text starts later."
            )
            if result.get("pages_not_read"):
                message += " " + " ".join(result["pages_not_read"])
            return message
        return f"No text could be read from this {result['document_type']} file."

    def _analyze_pdf(
        self,
        doc_bytes: bytes,
        url: str,
        max_pages: int,
        extract_metadata: bool,
        deadline: float,
    ) -> dict[str, Any]:
        """Analyze PDF document."""
        from pypdf import PdfReader
        from pypdf.errors import DependencyError, PyPdfError

        # pypdf raises built-in errors too on a damaged file.
        unreadable = (
            PyPdfError,
            DependencyError,
            ValueError,
            KeyError,
            IndexError,
            TypeError,
            AttributeError,
            RecursionError,
            zlib.error,
        )
        texts: list[str] = []
        ocr_pages: list[int] = []
        not_read: list[str] = []
        try:
            reader = PdfReader(io.BytesIO(doc_bytes))
            metadata = {}
            if extract_metadata and reader.metadata:
                metadata = {
                    name: str(reader.metadata.get(f"/{name.title()}") or "")
                    for name in ("title", "author", "subject")
                }
            total_pages = len(reader.pages)
            pages_to_extract = min(total_pages, max_pages)
            for index in range(pages_to_extract):
                _check_deadline(deadline)
                page = reader.pages[index]
                text = page.extract_text()
                if not text.strip():
                    text, problems = self._ocr_page(reader, page, deadline, unreadable)
                    if text:
                        ocr_pages.append(index + 1)
                    not_read.extend(f"Page {index + 1}: {problem}" for problem in problems)
                texts.append(text)
        except unreadable as e:
            logger.warning("PDF could not be read: %s", e)
            raise DocumentError(
                f"Could not read this PDF ({type(e).__name__}). It may be damaged, password "
                "protected or not a PDF."
            ) from e

        full_text = "\n\n".join(text for text in texts if text)
        result = {
            "status": "success",
            "url": url,
            "document_type": "pdf",
            "total_pages": total_pages,
            "pages_extracted": pages_to_extract,
            "metadata": metadata,
            "text": full_text,
            "text_length": len(full_text),
            "ocr_used": bool(ocr_pages),
            "ocr_pages": ocr_pages,
            "timestamp": datetime.now().isoformat(),
        }
        if not_read:
            result["pages_not_read"] = not_read
        return result

    def _ocr_page(
        self,
        reader: Any,
        page: Any,
        deadline: float,
        unreadable: tuple[type, ...],
    ) -> tuple[str, list[str]]:
        """The text in the pictures of a page without a text layer, and why
        any of them could not be read."""
        content = page.get_contents()
        if content is None:
            return "", []
        resources = page.get("/Resources")
        if resources is None:
            return "", []

        texts: list[str] = []
        problems: list[str] = []
        drawn = _drawn_images(reader, content, resources.get_object())
        # A picture drawn twice on one page is read once.
        pictures = {tuple(key): xobject for key, xobject in drawn}
        for key, xobject in pictures.items():
            _check_deadline(deadline)
            try:
                # Checked before decoding, which is what takes the memory.
                _check_pixels(int(xobject["/Width"]), int(xobject["/Height"]))
                image = page.images[list(key)].image
                if page.rotation % 360:
                    image = image.rotate(-page.rotation, expand=True)
                texts.append(_image_text(image, deadline))
            except DocumentTooSlow:
                raise
            except DocumentError as e:
                problems.append(str(e))
            except (*unreadable, OSError, NotImplementedError) as e:
                logger.warning("PDF page image could not be decoded: %s", e)
                problems.append(f"a picture could not be decoded ({type(e).__name__}).")
        return "\n".join(text for text in texts if text), problems

    def _analyze_docx(self, doc_bytes: bytes, url: str, extract_metadata: bool) -> dict[str, Any]:
        """Analyze Word document."""
        from docx import Document
        from docx.opc.exceptions import OpcError
        from lxml import etree

        try:
            document = Document(io.BytesIO(doc_bytes))
            paragraphs = [p.text for p in document.paragraphs]
            metadata = {}
            if extract_metadata:
                properties = document.core_properties
                metadata = {
                    "title": properties.title or "",
                    "author": properties.author or "",
                    "subject": properties.subject or "",
                }
        except (
            OpcError,
            zipfile.BadZipFile,
            zlib.error,
            etree.LxmlError,
            # python-docx's answer to a zip that is not a Word document.
            KeyError,
            ValueError,
        ) as e:
            logger.warning("Word document could not be read: %s", e)
            raise DocumentError(
                f"Could not read this Word document ({type(e).__name__}). It may be damaged, "
                "password protected or not a .docx file."
            ) from e

        full_text = "\n\n".join(text for text in paragraphs if text.strip())
        return {
            "status": "success",
            "url": url,
            "document_type": "docx",
            "paragraphs": len(paragraphs),
            "metadata": metadata,
            "text": full_text,
            "text_length": len(full_text),
            "timestamp": datetime.now().isoformat(),
        }

    def _analyze_text(self, doc_bytes: bytes, url: str, doc_type: str) -> dict[str, Any]:
        """Analyze text-based document."""
        if b"\x00" in doc_bytes:
            raise DocumentError(
                "This is a binary file, not a text document. Supported: PDF, .docx, text and "
                "images. A legacy .doc file has to be converted to .docx or PDF first."
            )
        try:
            text = doc_bytes.decode("utf-8")
        except UnicodeDecodeError:
            text = doc_bytes.decode("latin-1")

        return {
            "status": "success",
            "url": url,
            "document_type": doc_type,
            "text": text,
            "text_length": len(text),
            "lines": len(text.split("\n")),
            "timestamp": datetime.now().isoformat(),
        }

    def _analyze_image(self, image_bytes: bytes, url: str, deadline: float) -> dict[str, Any]:
        """Analyze image with OCR."""
        from PIL import Image

        try:
            image = Image.open(io.BytesIO(image_bytes))
        except Image.DecompressionBombError as e:
            raise DocumentError(
                f"This image is over the limit of {MAX_IMAGE_PIXELS:,} pixels. "
                "Use a smaller copy of it."
            ) from e
        except (OSError, ValueError, SyntaxError) as e:
            raise DocumentError(
                f"Could not read this image ({type(e).__name__}). It may be damaged or "
                "not an image."
            ) from e

        width, height = image.size
        image_format = image.format
        _check_pixels(width, height)
        text = _image_text(image, deadline)
        logger.info("OCR extracted %d characters from image", len(text))
        return {
            "status": "success",
            "url": url,
            "document_type": "image",
            "text": text,
            "text_length": len(text),
            "image_size": f"{width}x{height}",
            "image_format": image_format,
            "ocr_used": True,
            "timestamp": datetime.now().isoformat(),
        }
