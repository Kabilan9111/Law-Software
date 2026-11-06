import logging
from typing import Optional
from fastapi import APIRouter, HTTPException, Query, Request

from backend.app.config import settings
from backend.app.s3_service import s3_service

router = APIRouter(prefix="/api/storage/s3", tags=["S3 Storage Monitor & Explorer"])
logger = logging.getLogger("lexflow.storage_explorer")


@router.get("/stats")
def get_s3_storage_stats(
    force_refresh: bool = Query(False, description="Bypass in-memory cache and re-query S3")
):
    """
    Returns real-time AWS S3 bucket storage consumption, object count,
    quota utilization, and top-level directory breakdown.
    """
    try:
        stats = s3_service.get_bucket_storage_stats(force_refresh=force_refresh)
        return stats
    except Exception as e:
        logger.error(f"Failed to retrieve S3 storage statistics: {e}", exc_info=True)
        return {
            "bucket": settings.AWS_S3_BUCKET,
            "region": settings.AWS_REGION,
            "status": "error",
            "error": str(e),
            "total_bytes": 0,
            "total_bytes_formatted": "0 B",
            "total_objects": 0,
            "quota_bytes": getattr(settings, "S3_STORAGE_QUOTA_BYTES", None),
            "quota_bytes_formatted": None,
            "used_percent": None,
            "remaining_bytes": None,
            "remaining_bytes_formatted": None,
            "top_folders": [],
            "last_refreshed": None
        }


@router.get("/objects")
def list_s3_objects(
    prefix: str = Query("", description="Folder prefix to list (e.g. 'split_cases/')"),
    delimiter: str = Query("/", description="Delimiter for virtual directory grouping"),
    continuation_token: Optional[str] = Query(None, description="Pagination continuation token"),
    max_keys: int = Query(50, ge=1, le=200, description="Page size"),
    search: Optional[str] = Query(None, description="Optional search filter by filename or folder name")
):
    """
    Hierarchical file and folder explorer for the configured S3 bucket.
    Returns breadcrumbs, subfolders, files, and pagination tokens.
    Strictly read-only; no modification or deletion possible.
    """
    try:
        result = s3_service.explore_bucket(
            prefix=prefix,
            delimiter=delimiter,
            continuation_token=continuation_token,
            max_keys=max_keys,
            search=search
        )
        return result
    except Exception as e:
        logger.error(f"Failed to list S3 objects for prefix '{prefix}': {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"S3 explorer error: {str(e)}")


@router.get("/presigned-url")
def get_s3_presigned_url(
    key: str = Query(..., description="S3 object key"),
    inline: bool = Query(False, description="Whether to preview inline or force attachment download")
):
    """
    Generates a secure, short-lived pre-signed URL to view or download a file from S3.
    """
    clean_key = key.replace("\\", "/").lstrip("/")
    if not clean_key:
        raise HTTPException(status_code=400, detail="Missing or invalid object key.")

    # Check existence
    if not s3_service.file_exists(clean_key):
        raise HTTPException(status_code=404, detail="Object not found in S3 bucket.")

    try:
        url = s3_service.generate_presigned_url(
            s3_key=clean_key,
            expires_in=settings.S3_PRESIGNED_EXPIRY_SECONDS,
            inline=inline
        )
        return {
            "key": clean_key,
            "url": url,
            "expires_in": settings.S3_PRESIGNED_EXPIRY_SECONDS,
            "inline": inline
        }
    except Exception as e:
        logger.error(f"Failed to generate presigned URL for key '{clean_key}': {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to generate pre-signed link: {str(e)}")

