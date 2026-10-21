# LexFlow — Bulk PDF Case Splitter & Secure Document Link Generator

**LexFlow** is an enterprise legal-tech module designed for corporate law firms, financial institutions, and litigation teams. It automates the extraction, boundary detection, splitting, and secure distribution of high-volume consolidated case PDF bundles (hundreds or thousands of pages) containing multiple distinct legal cases.

---

## 1. System Architecture & Features

```
                   ┌────────────────────────────────────────┐
                   │        LexFlow Web Application         │
                   │   Ivory / Burgundy / Midnight Navy UI  │
                   └───────────────────┬────────────────────┘
                                       │ (REST API & Polling)
                   ┌───────────────────▼────────────────────┐
                   │             FastAPI Backend            │
                   └───────┬───────────┬────────────┬───────┘
                           │           │            │
            ┌──────────────▼───┐  ┌────▼─────┐ ┌────▼──────────────┐
            │ PyMuPDF Parser   │  │ Tesseract│ │ SQLite / Postgres │
            │ & Page Slicer    │  │ OCR      │ │ (SQLAlchemy Core) │
            └──────────────────┘  └──────────┘ └───────────────────┘
                           │
            ┌──────────────▼────────────────────────┐
            │  Private Encrypted Document Storage   │
            │  (Unguessable 256-bit Token Delivery) │
            └───────────────────────────────────────┘
```

### Key Capabilities:
- **Zero Page Loss Guarantee**: Validates that every single page from 1 to $N$ in the input PDF is partitioned into exactly one confirmed case with zero gaps, no overlaps, and no discarded pages.
- **Dynamic Case Reference Detection**: Detects arbitrary alphanumeric reference markers (e.g. `HDFC 2y83=02774 - 301`, `STATE/CR/992 - 12`) without hardcoding banks, prefix codes, or sequence numbers.
- **OCR Fallback**: Automatically invokes Tesseract OCR for scanned or image-based pages where selectable text is insufficient.
- **Header vs. Body Citation Disambiguation**: Distinguishes genuine case headers from in-text legal citations and internal annexure/exhibit references (`Annexure A-1`, `Exhibit B-1`).
- **Interactive Review Table**: Allows human review, inline start-page adjustment, case reference correction, and live page preview with high-res rendering before executing the split.
- **High-Entropy Secure Links**: Generates cryptographically unguessable access tokens (`secrets.token_urlsafe(32)`) served through `/d/{token}` with inline legal PDF viewer, time-based expiration, and instant revocation.
- **Audit Logging**: Full audit trail tracking every upload, scan, human review edit, confirmation, split, document access, and revocation.

---

## 2. Technology Stack

- **Python**: Core orchestrator and business logic.
- **PyMuPDF (`pymupdf`)**: Page-by-page text extraction, coordinate bounding box analysis, thumbnail rendering, and high-performance document slicing.
- **Tesseract OCR (`pytesseract`)**: Optical Character Recognition engine for scanned pages, with an automated simulation fallback for dev/testing environments.
- **FastAPI**: Asynchronous REST backend with OpenAPI/Swagger documentation (`/api/docs`).
- **SQLAlchemy**: Database ORM with SQLite for local development and clean migration paths to PostgreSQL.
- **Pillow (`PIL`)**: Image processing and rasterization for OCR preprocessing.
- **Vanilla Modern CSS & HTML**: Premium legal SaaS design system (Ivory `#F8F6F1`, Deep Burgundy `#80142B`, Midnight Navy `#0C1322`, Playfair Display & DM Sans typography).

---

## 3. Installation & Setup

### Prerequisites
- Python 3.10+ (tested on Python 3.13)
- pip

### 1. Install Dependencies
```bash
pip install -r requirements.txt
```

### 2. Tesseract OCR Engine Installation

#### Windows
1. Download the official installer from UB-Mannheim:
   https://github.com/UB-Mannheim/tesseract/wiki
2. Run the installer (default directory: `C:\Program Files\Tesseract-OCR\tesseract.exe`).
3. If installed to a non-standard directory, configure `TESSERACT_CMD` in `.env`:
   ```env
   TESSERACT_CMD=C:\Program Files\Tesseract-OCR\tesseract.exe
   ```

#### Linux (Ubuntu/Debian)
```bash
sudo apt-get update && sudo apt-get install -y tesseract-ocr
```

#### macOS (Homebrew)
```bash
brew install tesseract
```

> **Note on Testing & Fallback Mode:**
> LexFlow includes an intelligent test fallback mode. If Tesseract is not installed on the host machine, the application will operate cleanly in simulation mode for local testing without crashing.

### 3. Environment Configuration
Copy the template configuration file:
```bash
cp .env.example .env
```
Default `.env` settings:
```env
APP_ENV=development
HOST=127.0.0.1
PORT=8000
BASE_URL=http://localhost:8000
DATABASE_URL=sqlite:///./storage/lexflow.db
STORAGE_BASE_DIR=./storage
TESSERACT_CMD=C:\Program Files\Tesseract-OCR\tesseract.exe
OCR_THRESHOLD_CHARS=50
OCR_DPI=150
SECRET_KEY=lexflow-dev-secret-key-32-chars-minimum-length-needed
DEFAULT_TOKEN_EXPIRY_HOURS=72
MAX_UPLOAD_SIZE_MB=500
MAX_PAGES_LIMIT=5000
```

---

## 4. Running the Application

### Start the FastAPI Server
```bash
python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --reload
```

The application will be accessible at:
- **LexFlow Web Interface**: `http://localhost:8000`
- **Interactive API Swagger Docs**: `http://localhost:8000/api/docs`
- **ReDoc Documentation**: `http://localhost:8000/api/redoc`

---

## 5. User Workflow (5 Steps)

1. **Step A — Upload**: Drag and drop a bulk consolidated PDF. The system verifies that the file is an unencrypted, valid PDF within size and page limits.
2. **Step B — Scan & OCR**: PyMuPDF extracts text page by page. If text length is below the threshold, Tesseract OCR renders and extracts text. Background processing ensures browser responsiveness.
3. **Step C — Boundary Review**: The detected case list is displayed with sequence numbers, start/end pages, page counts, confidence scores, and warnings. The user can:
   - Click **Inspect Page** to view a page image alongside extracted text.
   - Adjust starting pages inline (with live recalculation).
   - Edit case reference identifiers.
   - Click **Confirm and Split All Cases** (strictly verifies zero page loss before proceeding).
4. **Step D — Split**: PyMuPDF creates individual PDFs containing only assigned pages with sanitized filenames (e.g., `HDFC_2y83_02774_Case_301_p1-3.pdf`). Documents are placed in private storage and hashed with SHA-256.
5. **Step E — Secure Links & Vault**:
   - Each case receives a clickable **Open document** link (`/d/{token}`).
   - Copy-to-clipboard action.
   - Download individual case PDF.
   - Download consolidated ZIP archive containing all split files.
   - Revoke access links at any time.

---

## 6. API Reference

| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/api/pdf-jobs` | Upload PDF and start background scanning job |
| `GET` | `/api/pdf-jobs` | List recent processing jobs |
| `GET` | `/api/pdf-jobs/{job_id}` | Retrieve job status, progress %, and detected cases |
| `GET` | `/api/pdf-jobs/{job_id}/cases` | List detected case boundaries and page ranges |
| `PATCH` | `/api/pdf-jobs/{job_id}/cases/{case_id}` | Edit case reference, sequence number, or start page |
| `POST` | `/api/pdf-jobs/{job_id}/recalculate` | Recompute adjacent ranges to maintain contiguous bounds |
| `POST` | `/api/pdf-jobs/{job_id}/confirm` | Confirm reviewed boundaries with Zero-Page-Loss check |
| `POST` | `/api/pdf-jobs/{job_id}/split` | Trigger splitting of confirmed cases into individual PDFs |
| `GET` | `/api/pdf-jobs/{job_id}/page-preview/{page_num}` | High-res thumbnail and text inspection for review |
| `GET` | `/api/documents` | List split case documents (supports `?job_id=` and `?search=`) |
| `GET` | `/api/documents/{document_id}` | Retrieve document metadata and active token |
| `GET` | `/api/documents/{document_id}/link` | Generate or retrieve authorized unguessable access link |
| `POST` | `/api/documents/{document_id}/revoke-link` | Revoke active access token(s) |
| `GET` | `/api/documents/bundle/zip?job_id={job_id}` | Download ZIP bundle of all split case PDFs |
| `GET` | `/d/{token}` | Validate secure token and serve inline PDF / viewer |
| `GET` | `/d/{token}?download=1` | Download PDF file as attachment |
| `GET` | `/api/documents/security/audit-logs` | Retrieve compliance and access audit logs |
| `GET` | `/api/health` | System health check and OCR engine diagnostics |

---

## 7. Security & Legal Document Privacy

- **Cryptographic Unguessable Tokens**: Access URLs use `secrets.token_urlsafe(32)` providing 256 bits of entropy. Database IDs and sequential case numbers are never used as access keys.
- **Private Storage**: Original uploads and split cases reside outside of any web-accessible root in `./storage/`. Files are only served through authenticated, token-validated endpoints.
- **Path Traversal Protection**: `LocalStorageProvider` verifies that all target paths resolve strictly within the designated storage directory, rejecting `../` traversal attacks.
- **Link Expiration & Instant Revocation**: Configurable token expiration (default 72h) and immediate revocation capabilities.
- **Cross-Document Isolation**: A token generated for Case 301 will never resolve to Case 302.
- **Audit Logging**: Every access attempt (successful, expired, revoked, or unauthorized) is permanently recorded in the `audit_logs` table.

---

## 8. Automated Testing

LexFlow includes a test suite covering all 14 scenarios specified in the requirements.

### Run the Test Suite:
```bash
python -m pytest backend/tests/ -v
```

### Covered Test Scenarios:
1. `test_standard_consecutive_cases`: Multiple consecutive case markers.
2. `test_standard_consecutive_cases`: Sequence starting at 301 rather than 1.
3. `test_standard_consecutive_cases`: Cases that occupy different page spans (e.g. 3, 3, 2).
4. `test_body_marker_citation_handling`: Case marker cited in letter body without creating false splits.
5. `test_scanned_page_with_ocr`: Scanned image pages requiring OCR fallback.
6. `test_sequence_gap_detection`: Missing or skipped sequence numbers (e.g. 301 to 304).
7. `test_duplicate_marker_detection`: Duplicate sequence numbers on adjacent boundaries.
8. `test_standard_consecutive_cases`: Final case continuing through the last page of the PDF.
9. `test_reject_invalid_corrupt_pdf` & `test_reject_encrypted_pdf`: Rejecting corrupt or encrypted files.
10. `validate_case_partitioning`: Zero-page-loss mathematical proof ($P_1 = 1$, $P_k = N$, $\sum \text{pages} = N$).
11. `test_split_pdf_for_case_isolation`: Output PDFs contain strictly the assigned pages.
12. `test_token_isolation`: Cross-document token isolation.
13. `test_expired_and_revoked_token_behavior`: Immediate rejection of expired and revoked tokens.
14. `test_full_api_workflow_end_to_end`: Complete upload $\rightarrow$ scan $\rightarrow$ review $\rightarrow$ split $\rightarrow$ link access $\rightarrow$ revocation lifecycle.

---

## 9. Production Deployment Guidelines

For production environments, configure:
1. **Database Migration to PostgreSQL**:
   Update `DATABASE_URL` in `.env`:
   ```env
   DATABASE_URL=postgresql+psycopg2://lexflow_user:secure_password@postgres-host:5432/lexflow_db
   ```
2. **Reverse Proxy (Nginx / Caddy)**:
   Deploy behind Nginx with SSL/TLS termination, HTTP/2, and client body size limits (`client_max_body_size 500M;`).
3. **Storage Provider**:
   Swap `LocalStorageProvider` for `S3StorageProvider` (implementing the `StorageProvider` interface in `backend/app/storage.py`) for private AWS S3 / Azure Blob Storage.
4. **Tesseract in Docker**:
   Use `tesseract-ocr` package in the Docker container image.
