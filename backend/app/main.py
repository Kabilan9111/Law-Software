import logging
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse

from backend.app.config import settings
from backend.app.database import init_db
from backend.app.routes import pdf_jobs, documents, viewer
from backend.app.ocr_engine import is_tesseract_available

# Configure root logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("lexflow.app")

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Initializing LexFlow database schema...")
    init_db()
    tess_status = "Available" if is_tesseract_available() else "Not Installed (Using Test Fallback)"
    logger.info(f"LexFlow backend initialized. Tesseract status: {tess_status}")
    yield

app = FastAPI(
    title="LexFlow Legal Document Suite",
    description="Bulk PDF Case Splitter and Secure Document Link Generator API",
    version="1.0.0",
    docs_url="/api/docs",
    redoc_url="/api/redoc",
    lifespan=lifespan
)

# CORS Middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include Routers
app.include_router(pdf_jobs.router)
app.include_router(documents.router)
app.include_router(viewer.router)

# Health & Diagnostics
@app.get("/api/health")
def health_check():
    return {
        "status": "healthy",
        "app": "LexFlow",
        "version": "1.0.0",
        "environment": settings.APP_ENV,
        "tesseract_available": is_tesseract_available(),
        "storage_dir": str(settings.STORAGE_BASE_DIR)
    }

# Mount Frontend static files
frontend_dir = settings.FRONTEND_DIR
if (frontend_dir / "css").exists():
    app.mount("/css", StaticFiles(directory=str(frontend_dir / "css")), name="css")
if (frontend_dir / "js").exists():
    app.mount("/js", StaticFiles(directory=str(frontend_dir / "js")), name="js")

# Serve Index HTML
@app.get("/")
def serve_index():
    index_file = frontend_dir / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    return JSONResponse(
        content={"message": "LexFlow API is running. Frontend index.html not yet deployed."},
        status_code=200
    )
