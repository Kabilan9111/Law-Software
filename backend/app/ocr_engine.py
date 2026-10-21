import os
import shutil
import logging
from pathlib import Path
from typing import Optional
from PIL import Image
import pytesseract
from backend.app.config import settings

logger = logging.getLogger("lexflow.ocr")

# Check if Tesseract is available
def get_tesseract_path() -> Optional[str]:
    # Check configured path first
    if settings.TESSERACT_CMD and Path(settings.TESSERACT_CMD).exists():
        return settings.TESSERACT_CMD
    
    # Check common Windows locations
    common_windows_paths = [
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe"),
    ]
    for p in common_windows_paths:
        if Path(p).exists():
            return p

    # Check system PATH
    which_path = shutil.which("tesseract")
    if which_path:
        return which_path
    
    return None

TESSERACT_EXE = get_tesseract_path()
if TESSERACT_EXE:
    pytesseract.pytesseract.tesseract_cmd = TESSERACT_EXE
    logger.info(f"Tesseract OCR detected and initialized: {TESSERACT_EXE}")
else:
    logger.warning("Tesseract OCR binary not found. Scanned image fallback will operate in simulation mode.")

def is_tesseract_available() -> bool:
    return TESSERACT_EXE is not None

# Test hook to simulate OCR for scanned PDF tests if Tesseract is not installed
_MOCK_OCR_REGISTRY = {}

def register_mock_ocr_text(page_hash_or_num: str, text: str):
    """Used in unit tests to simulate OCR output for scanned pages."""
    _MOCK_OCR_REGISTRY[page_hash_or_num] = text

def clear_mock_ocr_registry():
    _MOCK_OCR_REGISTRY.clear()

def extract_ocr_from_pixmap(pixmap, page_number: int = 1) -> str:
    """
    Renders PyMuPDF pixmap and runs Tesseract OCR.
    If Tesseract is not available, checks test mock registry or returns empty.
    """
    # Check test simulation registry first
    if str(page_number) in _MOCK_OCR_REGISTRY:
        return _MOCK_OCR_REGISTRY[str(page_number)]

    if not is_tesseract_available():
        logger.warning(f"OCR requested for page {page_number}, but Tesseract is not installed on this system.")
        return ""

    try:
        # Convert pixmap to PIL Image
        # pixmap.samples contains raw bytes
        img = Image.frombytes("RGB", [pixmap.width, pixmap.height], pixmap.samples)
        text = pytesseract.image_to_string(img, config="--psm 1 --oem 3")
        return text.strip()
    except Exception as e:
        logger.error(f"Error executing Tesseract OCR on page {page_number}: {e}")
        return ""
