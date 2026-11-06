import logging
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse

from backend.app.config import settings
from backend.app.database import init_db, SessionLocal
from backend.app.routes import pdf_jobs, documents, viewer, messaging, storage_explorer
from backend.app.ocr_engine import is_tesseract_available
from backend.app.messaging.templates_seed import seed_default_templates
from backend.app.messaging.worker import recover_interrupted_jobs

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
    
    # Seed default messaging templates and recover interrupted jobs
    db = SessionLocal()
    try:
        seed_default_templates(db)
    finally:
        db.close()
    
    recover_interrupted_jobs()

    tess_status = "Available" if is_tesseract_available() else "Not Installed (Using Test Fallback)"
    logger.info(f"LexFlow backend initialized. Tesseract status: {tess_status}")
    yield

app = FastAPI(
    title="LexFlow Legal Document Suite",
    description="Bulk PDF Case Splitter & Bulk Personalized Messaging API",
    version="1.1.0",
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
app.include_router(messaging.router)
app.include_router(storage_explorer.router)


# Health & Diagnostics
@app.get("/docs", include_in_schema=False)
def redirect_docs():
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url="/api/docs")

@app.get("/health", include_in_schema=False)
def redirect_health():
    from fastapi.responses import RedirectResponse
    return RedirectResponse(url="/api/health")

@app.get("/api/health")
def health_check():
    return {
        "status": "healthy",
        "app": "LexFlow",
        "version": "1.1.0",
        "environment": settings.APP_ENV,
        "tesseract_available": is_tesseract_available(),
        "storage_provider": "S3StorageProvider" if getattr(settings, "AWS_S3_BUCKET", None) else "LocalStorageProvider",
        "s3_bucket": settings.AWS_S3_BUCKET,
        "s3_region": settings.AWS_REGION,
        "storage_dir": str(settings.STORAGE_BASE_DIR)
    }

# Mount Frontend static files
frontend_dir = settings.FRONTEND_DIR
if (frontend_dir / "css").exists():
    app.mount("/css", StaticFiles(directory=str(frontend_dir / "css")), name="css")
if (frontend_dir / "js").exists():
    app.mount("/js", StaticFiles(directory=str(frontend_dir / "js")), name="js")

# Mount demo_samples for convenient testing of client spreadsheet
demo_samples_dir = settings.PROJECT_ROOT / "demo_samples"
if demo_samples_dir.exists():
    app.mount("/demo_samples", StaticFiles(directory=str(demo_samples_dir)), name="demo_samples")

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
