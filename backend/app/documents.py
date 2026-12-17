"""Bounded local readers for project guideline documents."""
import csv
import html
import io
import json
import os
import re
import subprocess
import tempfile
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from xml.etree.ElementTree import ParseError

from defusedxml.common import DefusedXmlException
from defusedxml import ElementTree as SafeET

BOOKS = {".xlsx"}
TEXT_FORMATS = {".txt", ".md", ".json", ".yaml", ".yml", ".xml", ".csv", ".html", ".htm", ".rtf"}
GUIDELINE_FORMATS = BOOKS | TEXT_FORMATS | {".pdf", ".docx", ".odt", ".pptx",
                                              ".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp"}
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp"}


class _HTMLText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.ignored = 0

    def handle_data(self, data):
        if self.ignored:
            return
        text = " ".join(data.split())
        if text:
            self.parts.append(text)

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.ignored += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.ignored:
            self.ignored -= 1


def _read_text(path, max_chars):
    raw = path.read_bytes()
    if len(raw) > max_chars * 8:
        raise ValueError("Guideline document is too large to decode safely.")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            raise ValueError(f"{path.name} is not valid UTF-16 text.") from None
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            try:
                return raw.decode("cp1252")
            except UnicodeDecodeError:
                raise ValueError(f"{path.name} has an unsupported text encoding. Save it as UTF-8 and retry.") from None


def _safe_package(path, settings):
    try:
        with zipfile.ZipFile(path) as archive:
            members = archive.infolist()
            names = [item.filename for item in members]
            if len(names) != len(set(names)):
                raise ValueError("Guideline package contains duplicate archive entries.")
            expanded = sum(item.file_size for item in members)
            if expanded > settings.max_guideline_uncompressed_mb * 1024**2:
                raise ValueError("Guideline package exceeds the configured expanded-size limit.")
            for item in members:
                if item.flag_bits & 1:
                    raise ValueError("Encrypted Office documents are not supported.")
                name = item.filename.replace("\\", "/")
                if name.startswith("/") or re.match(r"^[A-Za-z]:", name) or ".." in name.split("/"):
                    raise ValueError("Guideline package contains an unsafe archive path.")
                if item.file_size and item.compress_size == 0:
                    raise ValueError("Guideline package contains an invalid compressed entry.")
                if item.compress_size and item.file_size / item.compress_size > 1000:
                    raise ValueError("Guideline package contains an extreme compression ratio.")
                if item.file_size > settings.max_guideline_xml_mb * 1024**2 and name.endswith(".xml"):
                    raise ValueError("Guideline package contains an oversized XML document.")
            return archive.namelist()
    except zipfile.BadZipFile:
        raise ValueError(f"{path.name} is not a valid Office document.") from None


def _ocr(paths, work):
    if not paths:
        return {}
    if os.name != "nt":
        raise ValueError("Scanned guideline pages require local Windows OCR. Add a searchable PDF or text transcript.")
    script = Path(__file__).with_name("read_scans.ps1")
    if not script.is_file():
        raise ValueError("The local OCR helper is missing. Restore backend/app/read_scans.ps1.")
    manifest = work / "ocr-input.json"
    result = work / "ocr-output.json"
    manifest.write_text(json.dumps([str(path.resolve()) for path in paths]), encoding="utf-8")
    try:
        run = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(script), "-Manifest", str(manifest), "-Destination", str(result)],
            capture_output=True, text=True, timeout=180, check=False,
        )
    except subprocess.TimeoutExpired:
        raise ValueError("Local OCR timed out. Split the scanned guideline into smaller files.") from None
    if run.returncode or not result.is_file():
        raise ValueError("Local OCR could not read scanned pages. Install a Windows OCR language pack.")
    try:
        payload = json.loads(result.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        raise ValueError("Local OCR returned an unreadable result.") from None
    return payload if isinstance(payload, dict) else {}


def _to_png(image, destination, settings):
    from PIL import Image, UnidentifiedImageError
    try:
        with Image.open(image) as source:
            if source.width > settings.image_max_dimension or source.height > settings.image_max_dimension:
                raise ValueError("Embedded guideline image exceeds the configured dimension limit.")
            if source.width * source.height > settings.image_max_pixels:
                raise ValueError("Embedded guideline image exceeds the configured pixel limit.")
            source.seek(0)
            source.convert("RGB").save(destination, format="PNG")
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError):
        raise ValueError(f"{getattr(image,'name','Embedded image')} is not a supported readable image.") from None
    return destination


def _docx_text(path, settings):
    names = _safe_package(path, settings)
    from docx import Document
    doc = Document(path)
    parts = []
    for paragraph in doc.paragraphs:
        text = paragraph.text.strip()
        if text:
            parts.append(text)
    for table_index, table in enumerate(doc.tables, 1):
        parts.append(f"Table {table_index}:")
        parts.extend(" | ".join(cell.text.strip().replace("\n", " / ") for cell in row.cells)
                     for row in table.rows)
    for section in doc.sections:
        for paragraph in section.header.paragraphs + section.footer.paragraphs:
            if paragraph.text.strip():
                parts.append(paragraph.text.strip())
    with zipfile.ZipFile(path) as archive:
        media = [name for name in names if name.startswith("word/media/") and
                 Path(name).suffix.lower() in _IMAGE_SUFFIXES]
        if len(media) > settings.max_guideline_images:
            raise ValueError("DOCX guideline contains too many embedded images to inspect safely.")
        image_paths = []
        total = 0
        with tempfile.TemporaryDirectory(dir=path.parent, prefix="guideline-media-") as temp:
            folder = Path(temp)
            for index, name in enumerate(media):
                info = archive.getinfo(name)
                total += info.file_size
                if info.file_size > settings.max_guideline_image_mb * 1024**2 or total > settings.max_guideline_image_total_mb * 1024**2:
                    raise ValueError("DOCX embedded images exceed the configured size limits.")
                target = folder / f"image-{index}.png"
                raw = archive.read(name)
                image_paths.append(_to_png(io.BytesIO(raw), target, settings))
            if image_paths:
                ocr = _ocr(image_paths, folder)
                for index, image_path in enumerate(image_paths):
                    lines = ocr.get(image_path.stem, [])
                    if lines:
                        parts.append(f"Embedded image {index+1} OCR:\n" + "\n".join(lines))
    return "\n".join(parts), []


def _package_media_text(path, names, prefixes, settings, media_dir):
    images = [name for name in names if name.startswith(prefixes) and
              Path(name).suffix.lower() in _IMAGE_SUFFIXES]
    if not images:
        return []
    if len(images) > settings.max_guideline_images:
        raise ValueError("Office guideline contains too many embedded images to inspect safely.")
    with zipfile.ZipFile(path) as archive:
        total = 0
        prepared = []
        with tempfile.TemporaryDirectory(dir=media_dir, prefix="office-media-") as temp:
            folder = Path(temp)
            for index, name in enumerate(images):
                info = archive.getinfo(name)
                total += info.file_size
                if info.file_size > settings.max_guideline_image_mb * 1024**2 or total > settings.max_guideline_image_total_mb * 1024**2:
                    raise ValueError("Office embedded images exceed the configured size limits.")
                prepared.append(_to_png(io.BytesIO(archive.read(name)), folder / f"image-{index}.png", settings))
            ocr = _ocr(prepared, folder)
            return [f"Embedded image {index+1} OCR:\n" + "\n".join(ocr[path.stem])
                    for index, path in enumerate(prepared) if ocr.get(path.stem)]


def _pdf_text(path, settings, work):
    import fitz
    try:
        with fitz.open(path) as pdf:
            if pdf.page_count > 500:
                raise ValueError("Guideline PDF exceeds the 500-page safety limit.")
            parts, scanned = [], []
            for number, page in enumerate(pdf, 1):
                text = page.get_text("text").strip()
                if len(text) < 20:
                    if len(scanned) >= settings.max_guideline_images:
                        raise ValueError("PDF has too many scanned pages to inspect safely.")
                    if page.rect.width * page.rect.height * 2.25 > settings.image_max_pixels:
                        raise ValueError("A scanned PDF page exceeds the configured pixel limit.")
                    image = page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False)
                    target = work / f"page-{number:04d}.png"
                    image.save(target)
                    scanned.append(target)
                    parts.append(f"Page {number} (scanned; local OCR follows):")
                else:
                    parts.append(f"Page {number}:\n{text}")
            ocr = _ocr(scanned, work)
            for image in scanned:
                lines = ocr.get(image.stem, [])
                if lines:
                    parts.append("\n".join(lines))
            return "\n\n".join(parts), []
    except fitz.FileDataError:
        raise ValueError(f"{path.name} is not a valid PDF.") from None


def _pptx_text(path, settings, media_dir):
    names = _safe_package(path, settings)
    slides = sorted((n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                    key=lambda n: int(re.search(r"slide(\d+)", n).group(1)))
    if not slides:
        raise ValueError("Presentation contains no readable slides.")
    parts = []
    with zipfile.ZipFile(path) as archive:
        for number, slide in enumerate(slides, 1):
            root = SafeET.fromstring(archive.read(slide))
            values = [node.text.strip() for node in root.iter()
                      if node.tag.endswith("}t") and node.text and node.text.strip()]
            if values:
                parts.append(f"Slide {number}:\n" + "\n".join(values))
    parts.extend(_package_media_text(path,names,("ppt/media/",),settings,media_dir))
    warnings = ["Review image and diagram content alongside the extracted slide text."]
    return "\n\n".join(parts), warnings


def _odt_text(path, settings, media_dir):
    names = _safe_package(path, settings)
    with zipfile.ZipFile(path) as archive:
        root = SafeET.fromstring(archive.read("content.xml"))
    parts = []
    for node in root.iter():
        if node.tag.endswith(("}p", "}h")):
            text = "".join(node.itertext()).strip()
            if text:
                parts.append(text)
    parts.extend(_package_media_text(path,names,("Pictures/",),settings,media_dir))
    return "\n".join(parts), ["Review embedded images alongside the extracted ODT text."]


def read_document(path, name, settings, media_dir):
    """Return bounded text/structure without uploading the source to a model."""
    path = Path(path)
    suffix = Path(name).suffix.lower()
    if suffix not in GUIDELINE_FORMATS - BOOKS:
        raise ValueError("Supported guidelines: XLSX, PDF, DOCX, ODT, PPTX, TXT, Markdown, JSON, YAML, XML, CSV, HTML, RTF, and common images.")
    media_dir = Path(media_dir)
    media_dir.mkdir(parents=True, exist_ok=True)
    warnings = []
    structured = None
    if suffix in (".txt", ".md", ".csv", ".html", ".htm", ".rtf", ".json", ".yaml", ".yml", ".xml"):
        raw = _read_text(path, settings.max_guideline_text_chars)
        if suffix == ".json":
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path.name} has invalid JSON at line {exc.lineno}.") from None
            structured = parsed if isinstance(parsed, dict) else None
            text = json.dumps(parsed, ensure_ascii=False, indent=2)
        elif suffix == ".csv":
            rows = list(csv.reader(io.StringIO(raw)))
            text = "\n".join("| " + " | ".join(cell.strip() for cell in row) + " |" for row in rows)
        elif suffix == ".xml":
            try:
                root = SafeET.fromstring(raw)
            except (ParseError, DefusedXmlException, ValueError):
                raise ValueError(f"{path.name} is not valid or safe XML.") from None
            lines = []
            def visit(node, parents=()):
                tag = node.tag.rsplit("}",1)[-1]
                current = (*parents,tag)
                children = [child for child in list(node)]
                value = " ".join(" ".join(node.itertext()).split())
                if not children and value:
                    lines.append(".".join(current)+": "+value)
                else:
                    for child in children:
                        visit(child,current)
            visit(root)
            text = "\n".join(lines)
        elif suffix in (".html", ".htm"):
            parser = _HTMLText()
            parser.feed(raw)
            text = "\n".join(parser.parts)
        elif suffix == ".rtf":
            text = html.unescape(re.sub(r"\\'[0-9a-fA-F]{2}|\\[a-zA-Z]+-?\d* ?|[{}]", " ", raw))
        else:
            text = raw
    elif suffix == ".docx":
        text, warnings = _docx_text(path, settings)
    elif suffix == ".pdf":
        with tempfile.TemporaryDirectory(dir=media_dir, prefix="pdf-") as temp:
            text, warnings = _pdf_text(path, settings, Path(temp))
    elif suffix == ".pptx":
        text, warnings = _pptx_text(path, settings,media_dir)
    elif suffix == ".odt":
        text, warnings = _odt_text(path, settings,media_dir)
    else:
        from PIL import Image
        try:
            with Image.open(path) as image:
                frames = getattr(image, "n_frames", 1)
                if frames > settings.max_guideline_images:
                    raise ValueError("Guideline image contains too many frames to inspect safely.")
                if image.width > settings.image_max_dimension or image.height > settings.image_max_dimension:
                    raise ValueError("Guideline image exceeds the configured dimension limit.")
                if image.width * image.height > settings.image_max_pixels:
                    raise ValueError("Guideline image exceeds the configured pixel limit.")
                paths = []
                with tempfile.TemporaryDirectory(dir=media_dir, prefix="image-") as temp:
                    folder = Path(temp)
                    for index in range(frames):
                        image.seek(index)
                        target = folder / f"page-{index+1:04d}.png"
                        image.convert("RGB").save(target, format="PNG")
                        paths.append(target)
                    ocr = _ocr(paths, folder)
                    text = "\n\n".join(f"Page {i+1}:\n" + "\n".join(ocr.get(p.stem, []))
                                       for i, p in enumerate(paths) if ocr.get(p.stem))
        except ValueError:
            raise
        except OSError:
            raise ValueError(f"{path.name} is not a supported readable image.") from None
        except Exception:
            raise ValueError(f"{path.name} is not a supported readable image.") from None
    text = text.strip()
    if len(text) > settings.max_guideline_text_chars:
        raise ValueError("Guideline text exceeds the configured character limit; split the document.")
    if not text:
        raise ValueError(f"No readable text was found in {path.name}. Check its scan quality or provide a transcript.")
    return {"text": text, "structured": structured, "warnings": warnings, "visuals": []}
