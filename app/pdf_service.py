import io
import logging
import re
from collections import defaultdict
from pathlib import Path

from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.errors import DependencyError
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

logger = logging.getLogger(__name__)

_CJK_FONT = "STSong-Light"
pdfmetrics.registerFont(UnicodeCIDFont(_CJK_FONT))

DEFAULT_REIMBURSE_TO = "Mirna"

# 发票号 can hold several numbers (``26952000004545250921 / 26952000004545511456``).
# ``/`` is stripped by build_pdf_filename, so the filename ends up with spaces
# between the numbers — accept both forms, otherwise the merge step skips the
# record and produces 0 merged PDFs.
_RECORD_PDF_NAME_RE = re.compile(
    r"^(?P<reimburse_to>.+)_(?P<number>NoNum|\d+(?:[\s/,、]+\d+)*)_(?P<name>.+)\.pdf$",
    re.IGNORECASE,
)


def resolve_reimburse_to(value) -> str:
    """Use Mirna when 报销给谁 is missing or blank."""
    if value is None:
        return DEFAULT_REIMBURSE_TO
    text = str(value).strip()
    return text or DEFAULT_REIMBURSE_TO


def sanitize_filename_part(value: str) -> str:
    forbidden = set('/\\:*?"<>|')
    sanitized = "".join(char for char in str(value) if char not in forbidden).strip()
    return sanitized or "unknown"


def build_pdf_filename(number, reimburse_to, name):
    filename = f"{reimburse_to}_{number}_{name}.pdf"
    forbidden = set('/\\:*?"<>|')
    sanitized = "".join(char for char in filename if char not in forbidden).strip()
    sanitized = re.sub(r"\s{2,}", " ", sanitized)
    return sanitized or "output.pdf"


def _number_sort_key(number: str) -> int:
    """Sort by the first invoice number when a record has several."""
    if number.lower() == "nonum":
        return -1
    match = re.search(r"\d+", number)
    if not match:
        return -1
    return int(match.group(0))


def parse_record_pdf_filename(path: Path | str) -> dict | None:
    """Parse ``{reimburse_to}_{number}_{name}.pdf`` produced by build_pdf_filename."""
    name = Path(path).name
    if name.lower().startswith("merged_"):
        return None
    match = _RECORD_PDF_NAME_RE.match(name)
    if not match:
        return None
    number = match.group("number")
    return {
        "reimburse_to": match.group("reimburse_to"),
        "number": number,
        "name": match.group("name"),
        "sort_key": _number_sort_key(number),
    }


def _group_and_leftovers(pdf_paths) -> tuple[dict[str, list[tuple[int, Path]]], list[tuple[int, Path]]]:
    """Split record PDFs into per-person groups plus names that cannot be parsed."""
    grouped: dict[str, list[tuple[int, Path]]] = defaultdict(list)
    leftovers: list[tuple[int, Path]] = []
    for raw_path in pdf_paths:
        path = Path(raw_path)
        parsed = parse_record_pdf_filename(path)
        if parsed is None:
            logger.warning("Unrecognized PDF name for person merge: %s", path.name)
            leftovers.append((0, path))
            continue
        grouped[parsed["reimburse_to"]].append((parsed["sort_key"], path))
    return grouped, leftovers


def group_pdf_paths_by_reimburse_to(pdf_paths) -> dict[str, list[Path]]:
    """Group record PDFs by reimbursed person, sorted by number within each group."""
    grouped, _leftovers = _group_and_leftovers(pdf_paths)
    return {
        person: [path for _, path in sorted(items, key=lambda item: (item[0], item[1].name))]
        for person, items in grouped.items()
    }


def merge_pdfs_by_reimburse_to(pdf_paths, output_dir, *, prefix: str = "merged") -> list[Path]:
    """Merge PDFs that share the same reimbursed person into one file each.

    Names that cannot be parsed are still merged into ``{prefix}_未分组.pdf`` so a
    naming surprise never silently drops pages from the deliverable.
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    merged_paths: list[Path] = []

    grouped, leftovers = _group_and_leftovers(pdf_paths)
    for person, items in sorted(grouped.items()):
        paths = [path for _, path in sorted(items, key=lambda item: (item[0], item[1].name))]
        if not paths:
            continue
        merged_path = output_dir / f"{prefix}_{sanitize_filename_part(person)}.pdf"
        merge_pdfs(paths, merged_path)
        merged_paths.append(merged_path)
        logger.info(
            "Merged %s PDF(s) for '%s' -> %s",
            len(paths),
            person,
            merged_path.name,
        )

    if leftovers:
        fallback_path = output_dir / f"{prefix}_未分组.pdf"
        merge_pdfs([path for _, path in leftovers], fallback_path)
        merged_paths.append(fallback_path)
        logger.warning(
            "Merged %s PDF(s) with unrecognized names into %s",
            len(leftovers),
            fallback_path.name,
        )

    return merged_paths


def is_pdf_file(file_path):
    path = Path(file_path)

    try:
        with path.open("rb") as file_obj:
            return file_obj.read(5) == b"%PDF-"
    except Exception:
        return False


def create_pdf(downloaded_items, output_filename, label_text=None):
    writer = PdfWriter()
    output_path = Path(output_filename)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    a4_width, a4_height = A4

    for item in downloaded_items:
        file_path = Path(item["path"])
        file_type = item["type"]

        if file_type == "image":
            packet = io.BytesIO()
            pdf_canvas = canvas.Canvas(packet, pagesize=A4)

            try:
                image = Image.open(file_path)
                image_width, image_height = image.size

                margin = 20
                max_width = a4_width - 2 * margin
                max_height = a4_height - 2 * margin

                scale_w = max_width / image_width
                scale_h = max_height / image_height
                scale = min(scale_w, scale_h)

                new_width = image_width * scale
                new_height = image_height * scale

                x = (a4_width - new_width) / 2
                y = (a4_height - new_height) / 2

                pdf_canvas.drawImage(str(file_path), x, y, width=new_width, height=new_height)

                if label_text:
                    pdf_canvas.setFont(_CJK_FONT, 10)
                    pdf_canvas.drawString(10, a4_height - 15, str(label_text))

                pdf_canvas.showPage()
                pdf_canvas.save()

                packet.seek(0)
                writer.append_pages_from_reader(PdfReader(packet))
            except Exception as exc:
                logger.error("Error adding image to PDF %s: %s", file_path, exc)

        elif file_type == "pdf":
            try:
                reader = PdfReader(file_path)
                for page in reader.pages:
                    if label_text:
                        packet = io.BytesIO()
                        page_width = float(page.mediabox.width)
                        page_height = float(page.mediabox.height)

                        pdf_canvas = canvas.Canvas(packet, pagesize=(page_width, page_height))
                        pdf_canvas.setFont(_CJK_FONT, 10)
                        pdf_canvas.drawString(10, page_height - 15, str(label_text))
                        pdf_canvas.save()

                        packet.seek(0)
                        watermark_page = PdfReader(packet).pages[0]
                        page.merge_page(watermark_page)

                    writer.add_page(page)
            except DependencyError:
                logger.error(
                    "Error merging PDF %s: encrypted PDF needs 'cryptography' installed.",
                    file_path,
                )
            except Exception as exc:
                logger.error("Error merging PDF %s: %s", file_path, exc)

    with output_path.open("wb") as file_obj:
        writer.write(file_obj)


def merge_pdfs(pdf_paths, output_path):
    """Merge multiple PDF files into a single PDF in the given order."""
    writer = PdfWriter()
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    for path in pdf_paths:
        path = Path(path)
        if not path.exists():
            logger.warning("PDF not found, skipping merge: %s", path)
            continue

        try:
            reader = PdfReader(str(path))
            for page in reader.pages:
                writer.add_page(page)
        except DependencyError:
            logger.error(
                "Error merging PDF %s: encrypted PDF needs 'cryptography' installed.",
                path,
            )
        except Exception as exc:
            logger.error("Error merging PDF %s: %s", path, exc)

    with output_path.open("wb") as file_obj:
        writer.write(file_obj)
