import os
os.environ["DISABLE_SQLALCHEMY_CEXT"] = "1"
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse

from app.config import settings
from app.database import init_db, SessionLocal
from app.routes import pdf_jobs, documents, viewer, messaging, storage_explorer
from app.auth import router as auth_router, extract_token_from_request, decode_access_token
from app.ocr_engine import is_tesseract_available
from app.messaging.templates_seed import seed_default_templates
from app.messaging.worker import recover_interrupted_jobs
from app.messaging.dynamodb_tracking import dynamodb_tracking

# Configure root logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("lexflow.app")

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Initializing LexFlow database schema...")
    try:
        init_db()
    except Exception as ex:
        logger.critical(f"FATAL: Database initialization failed: {ex}", exc_info=True)
        raise
    
    # Seed default messaging templates and recover interrupted jobs
    db = SessionLocal()
    try:
        seed_default_templates(db)
    finally:
        db.close()
    
    recover_interrupted_jobs()

    # Check/create DynamoDB EmailTrackingHistory table on startup
    try:
        ddb_ready = dynamodb_tracking.ensure_table(wait_active=True)
        logger.info(f"DynamoDB EmailTrackingHistory status: {'ACTIVE' if ddb_ready else 'Unavailable (fallback mode)'}")
    except Exception as ex:
        logger.warning(f"DynamoDB startup verification skipped/failed: {ex}")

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
app.include_router(auth_router)
app.include_router(pdf_jobs.router)
app.include_router(documents.router)
app.include_router(viewer.router)
app.include_router(messaging.router)
app.include_router(storage_explorer.router)

# Role-Based Backend Access Control Middleware
@app.middleware("http")
async def role_access_middleware(request: Request, call_next):
    token = extract_token_from_request(request)
    if token:
        payload = decode_access_token(token)
        if payload and payload.get("role") == "bank":
            path = request.url.path
            method = request.method
            
            # Enforce that Bank users cannot access Admin modules or APIs
            is_admin_only = False
            if path.startswith("/api/pdf-jobs"):
                is_admin_only = True
            elif path.startswith("/api/documents") and not path.startswith("/api/documents/public"):
                is_admin_only = True
            elif path.startswith("/api/storage"):
                is_admin_only = True
            elif path.startswith("/api/audit"):
                is_admin_only = True
            elif (
                path.startswith("/api/messaging/upload") or
                path.startswith("/api/messaging/validate") or
                path.startswith("/api/messaging/templates")
            ):
                is_admin_only = True
            elif path == "/api/messaging/jobs" and method == "POST":
                is_admin_only = True
            elif path.startswith("/api/jobs") and method in ("POST", "PUT", "DELETE"):
                is_admin_only = True

            if is_admin_only:
                logger.warning(f"Bank role blocked from Admin API: {method} {path}")
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Access denied: Bank users cannot access Admin modules or APIs."}
                )

    return await call_next(request)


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
        "storage_dir": str(settings.STORAGE_BASE_DIR),
        "frontend": {
            "dir": str(settings.FRONTEND_DIR),
            "login_html": (settings.FRONTEND_DIR / "login.html").is_file(),
            "index_html": (settings.FRONTEND_DIR / "index.html").is_file(),
            "css": (settings.FRONTEND_DIR / "css").is_dir(),
            "js": (settings.FRONTEND_DIR / "js").is_dir(),
            "assets": (settings.FRONTEND_DIR / "assets").is_dir(),
        },
    }

# Mount Frontend static files
frontend_dir = settings.FRONTEND_DIR
if (frontend_dir / "css").exists():
    app.mount("/css", StaticFiles(directory=str(frontend_dir / "css")), name="css")
if (frontend_dir / "js").exists():
    app.mount("/js", StaticFiles(directory=str(frontend_dir / "js")), name="js")
if (frontend_dir / "assets").exists():
    app.mount("/assets", StaticFiles(directory=str(frontend_dir / "assets")), name="assets")

# Mount demo_samples for convenient testing of client spreadsheet
demo_samples_dir = settings.PROJECT_ROOT / "demo_samples"
if demo_samples_dir.exists():
    app.mount("/demo_samples", StaticFiles(directory=str(demo_samples_dir)), name="demo_samples")

# Primary Application Entry Point: Premium Login Page FIRST
@app.get("/")
@app.get("/login")
@app.get("/login.html")
def serve_login():
    login_file = frontend_dir / "login.html"
    if login_file.exists():
        return FileResponse(str(login_file))
    return JSONResponse(
        content={"message": "LexFlow Login frontend not yet deployed."},
        status_code=404
    )

# Preserved Dashboard Application (Gated with Session Verification)
@app.get("/dashboard")
@app.get("/dashboard.html")
@app.get("/index.html")
def serve_dashboard(request: Request):
    token = extract_token_from_request(request)
    payload = decode_access_token(token) if token else None
    if not payload:
        from fastapi.responses import RedirectResponse
        return RedirectResponse(url="/", status_code=302)

    dashboard_file = frontend_dir / "index.html"
    if dashboard_file.exists():
        return FileResponse(str(dashboard_file))
    return JSONResponse(
        content={"message": "LexFlow API is running. Frontend dashboard not yet deployed."},
        status_code=200
    )
