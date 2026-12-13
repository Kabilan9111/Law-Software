import io
from pathlib import Path
from typing import List, Tuple, Optional
from PIL import Image, ImageDraw, ImageFont
import pymupdf

def create_synthetic_pdf(
    pages_spec: List[dict],
    output_path: Optional[str] = None
) -> bytes:
    """
    Creates a synthetic PDF based on a list of page specifications.
    Each item in pages_spec is a dict:
    {
        "header_marker": Optional[str], # e.g. "HDFC 2y83=02774 - 301"
        "body_marker": Optional[str],   # e.g. "refer to earlier matter HDFC 2y83=02774 - 301"
        "body_text": str,
        "is_scanned": bool              # if True, embeds image without text layer
    }
    """
    doc = pymupdf.open()

    for idx, spec in enumerate(pages_spec):
        page_num = idx + 1
        page = doc.new_page(width=595, height=842) # A4 format

        is_scanned = spec.get("is_scanned", False)
        header_marker = spec.get("header_marker")
        body_marker = spec.get("body_marker")
        body_text = spec.get("body_text", f"Standard legal filing documentation for page {page_num}.")

        if is_scanned:
            # Create raster image without selectable text
            img = Image.new("RGB", (595, 842), color=(255, 255, 255))
            draw = ImageDraw.Draw(img)
            # Draw header marker on image
            if header_marker:
                draw.text((50, 50), f"OFFICIAL LEGAL FILING\nREF: {header_marker}", fill=(0, 0, 0))
            if body_text:
                draw.text((50, 150), f"[SCANNED DOCUMENT]\n{body_text}", fill=(30, 30, 30))

            img_bytes = io.BytesIO()
            img.save(img_bytes, format="PNG")
            img_bytes.seek(0)

            # Insert image onto page filling entire rect
            page.insert_image(page.rect, stream=img_bytes.getvalue())
        else:
            # Insert standard selectable text
            if header_marker:
                # Top header region (y ~ 50 to 80)
                page.insert_text(
                    pymupdf.Point(50, 50),
                    f"IN THE SPECIAL COMMERCIAL TRIBUNAL\nCASE REF: {header_marker}",
                    fontsize=12,
                    fontname="helv"
                )

            # Body section
            body_lines = [
                f"Page {page_num} of Proceedings.",
                body_text,
                "The parties hereby submit their statements in accordance with civil procedure."
            ]
            if body_marker:
                body_lines.append(f"Note: {body_marker}")

            full_body = "\n\n".join(body_lines)
            page.insert_text(
                pymupdf.Point(50, 250),
                full_body,
                fontsize=10,
                fontname="helv"
            )

    pdf_bytes = doc.tobytes()
    if output_path:
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "wb") as f:
            f.write(pdf_bytes)

    doc.close()
    return pdf_bytes


def generate_standard_consecutive_pdf(output_path: Optional[str] = None) -> bytes:
    """
    Scenario 1, 2, 3, 8:
    PDF with sequence starting at 301, multiple pages per case, continuing to final page.
    Case 301: Pages 1-3 (3 pages)
    Case 302: Pages 4-6 (3 pages)
    Case 303: Pages 7-8 (2 pages)
    Total: 8 pages.
    """
    specs = [
        # Case 301 (pages 1-3)
        {"header_marker": "HDFC 2y83=02774 - 301", "body_text": "Case 301 start page."},
        {"body_text": "Case 301 second page."},
        {"body_text": "Case 301 third page."},
        # Case 302 (pages 4-6)
        {"header_marker": "HDFC 2y83=02774 - 302", "body_text": "Case 302 start page."},
        {"body_text": "Case 302 second page."},
        {"body_text": "Case 302 third page."},
        # Case 303 (pages 7-8)
        {"header_marker": "HDFC 2y83=02774 - 303", "body_text": "Case 303 start page."},
        {"body_text": "Case 303 final page of PDF."},
    ]
    return create_synthetic_pdf(specs, output_path)


def generate_body_marker_pdf(output_path: Optional[str] = None) -> bytes:
    """
    Scenario 4:
    Case marker repeated in body text as a citation rather than a genuine case header.
    Page 1: Header HDFC 2y83=02774 - 101
    Page 2: Body mentions 'refer to previous case HDFC 2y83=02774 - 101'
    Page 3: Header HDFC 2y83=02774 - 102
    """
    specs = [
        {"header_marker": "HDFC 2y83=02774 - 101", "body_text": "Case 101 filing."},
        {"body_marker": "refer to connected case HDFC 2y83=02774 - 101 for context", "body_text": "Ongoing arguments."},
        {"header_marker": "HDFC 2y83=02774 - 102", "body_text": "Case 102 start."},
    ]
    return create_synthetic_pdf(specs, output_path)


def generate_sequence_gap_pdf(output_path: Optional[str] = None) -> bytes:
    """
    Scenario 6:
    Missing or skipped sequence number (e.g. 301 then jumps to 304).
    """
    specs = [
        {"header_marker": "HDFC 2y83=02774 - 301", "body_text": "Case 301."},
        {"body_text": "Case 301 continuation."},
        {"header_marker": "HDFC 2y83=02774 - 304", "body_text": "Case 304 start (jumped over 302 and 303)."},
    ]
    return create_synthetic_pdf(specs, output_path)


def generate_duplicate_marker_pdf(output_path: Optional[str] = None) -> bytes:
    """
    Scenario:
    Duplicate marker sequence number detected.
    """
    specs = [
        {"header_marker": "HDFC 2y83=02774 - 501", "body_text": "First instance of 501."},
        {"header_marker": "HDFC 2y83=02774 - 501", "body_text": "Second duplicate instance of 501."},
    ]
    return create_synthetic_pdf(specs, output_path)


def generate_scanned_page_pdf(output_path: Optional[str] = None) -> bytes:
    """
    Scenario 5:
    Scanned page with raster image only, requiring OCR fallback.
    """
    specs = [
        {"header_marker": "HDFC 2y83=02774 - 601", "body_text": "Normal selectable page."},
        {"header_marker": "HDFC 2y83=02774 - 602", "is_scanned": True, "body_text": "Scanned page requiring OCR."},
        {"body_text": "Normal selectable page continuing case 602."}
    ]
    return create_synthetic_pdf(specs, output_path)


def generate_encrypted_pdf(output_path: str) -> None:
    """
    Scenario 9:
    Password encrypted PDF.
    """
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text(pymupdf.Point(50, 50), "Encrypted Confidential Document")
    doc.save(
        output_path,
        encryption=getattr(pymupdf, "PDF_ENCRYPT_AES_256", 5),
        user_pw="password123",
        owner_pw="owner123"
    )
    doc.close()
