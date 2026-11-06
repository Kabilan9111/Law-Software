import io
import os
import time
import uuid
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO, List, Dict, Any, Optional, Union
import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from backend.app.config import settings

logger = logging.getLogger("lexflow.s3")


def format_bytes(size_bytes: int) -> str:
    """Format raw byte counts into clean human-readable units."""
    if size_bytes < 0:
        return "0 B"
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    elif size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.2f} MB"
    elif size_bytes < 1024 * 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024 * 1024):.2f} GB"
    else:
        return f"{size_bytes / (1024 * 1024 * 1024 * 1024):.2f} TB"


class S3StorageService:
    """
    Minimal, secure AWS S3 storage service for LexFlow.
    Region: ap-south-2 (Hyderabad, India)
    Bucket: lexflow-ggs-associates-documents-090369079963-ap-south-2-an
    Supports IAM roles, environment variables, or temporary STS credentials.
    Enforces HTTPS and SSE-S3 encryption.
    """

    def __init__(
        self,
        bucket_name: Optional[str] = None,
        region_name: Optional[str] = None
    ):
        self.bucket_name = bucket_name or settings.AWS_S3_BUCKET
        self.region_name = region_name or settings.AWS_REGION or "ap-south-2"
        self._client = None
        self._exists_cache: Dict[str, bool] = {}
        self._stats_cache: Optional[Dict[str, Any]] = None
        self._stats_cached_time: float = 0.0

    def _get_client(self):
        """Lazy-initialize thread-safe boto3 S3 client with standard credential chain."""
        if self._client is not None:
            return self._client

        # Client configuration enforcing HTTPS and retry logic
        client_config = Config(
            region_name=self.region_name,
            signature_version="s3v4",
            retries={"max_attempts": 3, "mode": "standard"},
            s3={"addressing_style": "virtual"}
        )

        session_kwargs: Dict[str, Any] = {
            "region_name": self.region_name
        }

        if getattr(settings, "AWS_PROFILE", None):
            session_kwargs["profile_name"] = settings.AWS_PROFILE

        if getattr(settings, "AWS_ACCESS_KEY_ID", None) and getattr(settings, "AWS_SECRET_ACCESS_KEY", None):
            session_kwargs["aws_access_key_id"] = settings.AWS_ACCESS_KEY_ID
            session_kwargs["aws_secret_access_key"] = settings.AWS_SECRET_ACCESS_KEY
            if getattr(settings, "AWS_SESSION_TOKEN", None):
                session_kwargs["aws_session_token"] = settings.AWS_SESSION_TOKEN

        session = boto3.Session(**session_kwargs)
        self._client = session.client(
            service_name="s3",
            region_name=self.region_name,
            config=client_config,
            use_ssl=True
        )
        return self._client

    def is_configured(self) -> bool:
        """Check if S3 bucket name is set."""
        return bool(self.bucket_name)

    def upload_file(
        self,
        content: Union[bytes, bytearray, BinaryIO, Path, str],
        s3_key: str,
        content_type: str = "application/pdf"
    ) -> str:
        """
        Uploads content to S3 with AES256 server-side encryption.
        Returns the standard POSIX s3_key.
        """
        client = self._get_client()
        clean_key = s3_key.replace("\\", "/").lstrip("/")

        extra_args: Dict[str, Any] = {
            "ContentType": content_type,
            "ServerSideEncryption": "AES256"
        }

        try:
            if isinstance(content, (bytes, bytearray)):
                client.put_object(
                    Bucket=self.bucket_name,
                    Key=clean_key,
                    Body=content,
                    **extra_args
                )
            elif isinstance(content, (str, Path)) and os.path.isfile(str(content)):
                client.upload_file(
                    Filename=str(content),
                    Bucket=self.bucket_name,
                    Key=clean_key,
                    ExtraArgs=extra_args
                )
            elif hasattr(content, "read"):
                # File-like binary stream
                client.upload_fileobj(
                    Fileobj=content,
                    Bucket=self.bucket_name,
                    Key=clean_key,
                    ExtraArgs=extra_args
                )
            else:
                raise ValueError("Unsupported content type for S3 upload.")

            logger.info(f"Successfully uploaded s3://{self.bucket_name}/{clean_key}")
            self._exists_cache[clean_key] = True
            return clean_key
        except ClientError as e:
            logger.error(f"S3 upload failed for key {clean_key}: {e}", exc_info=True)
            raise

    def download_file_bytes(self, s3_key: str) -> bytes:
        """Downloads file contents directly from S3 as bytes."""
        client = self._get_client()
        clean_key = s3_key.replace("\\", "/").lstrip("/")
        try:
            response = client.get_object(Bucket=self.bucket_name, Key=clean_key)
            return response["Body"].read()
        except ClientError as e:
            error_code = e.response.get("Error", {}).get("Code", "")
            if error_code in ("NoSuchKey", "404"):
                raise FileNotFoundError(f"S3 object not found: {clean_key}")
            logger.error(f"S3 get_object failed for key {clean_key}: {e}")
            raise

    def download_to_temp_file(self, s3_key: str, temp_dir: Optional[Path] = None) -> Path:
        """
        Downloads S3 object to a local temporary file for processing (e.g. PyMuPDF).
        Callers must clean up the temporary file after use.
        """
        clean_key = s3_key.replace("\\", "/").lstrip("/")
        target_dir = temp_dir or settings.TEMP_DIR
        target_dir.mkdir(parents=True, exist_ok=True)

        filename = os.path.basename(clean_key) or f"doc_{uuid.uuid4().hex[:8]}.pdf"
        temp_file_path = target_dir / f"s3_{uuid.uuid4().hex[:8]}_{filename}"

        client = self._get_client()
        try:
            client.download_file(
                Bucket=self.bucket_name,
                Key=clean_key,
                Filename=str(temp_file_path)
            )
            return temp_file_path
        except ClientError as e:
            if temp_file_path.exists():
                try:
                    temp_file_path.unlink()
                except Exception:
                    pass
            error_code = e.response.get("Error", {}).get("Code", "")
            if error_code in ("NoSuchKey", "404"):
                raise FileNotFoundError(f"S3 object not found: {clean_key}")
            logger.error(f"S3 download_file failed for key {clean_key}: {e}")
            raise

    def delete_file(self, s3_key: str) -> bool:
        """Deletes an object from S3."""
        client = self._get_client()
        clean_key = s3_key.replace("\\", "/").lstrip("/")
        try:
            client.delete_object(Bucket=self.bucket_name, Key=clean_key)
            logger.info(f"Deleted s3://{self.bucket_name}/{clean_key}")
            self._exists_cache[clean_key] = False
            return True
        except ClientError as e:
            logger.warning(f"S3 delete_object failed for key {clean_key}: {e}")
            return False

    def list_objects(self, prefix: str = "", max_keys: int = 1000) -> List[Dict[str, Any]]:
        """Lists objects in S3 matching a prefix."""
        client = self._get_client()
        clean_prefix = prefix.replace("\\", "/").lstrip("/")
        try:
            response = client.list_objects_v2(
                Bucket=self.bucket_name,
                Prefix=clean_prefix,
                MaxKeys=max_keys
            )
            contents = response.get("Contents", [])
            return [
                {
                    "key": item["Key"],
                    "size": item["Size"],
                    "last_modified": item["LastModified"].isoformat(),
                    "storage_class": item.get("StorageClass", "STANDARD")
                }
                for item in contents
            ]
        except ClientError as e:
            logger.error(f"S3 list_objects failed for prefix '{clean_prefix}': {e}")
            return []

    def generate_presigned_url(
        self,
        s3_key: str,
        client_filename: Optional[str] = None,
        expires_in: int = 3600,
        inline: bool = False
    ) -> str:
        """
        Generates a secure, temporary pre-signed S3 GET URL.
        Disallows public exposure; enforced expiration.
        """
        client = self._get_client()
        clean_key = s3_key.replace("\\", "/").lstrip("/")

        params: Dict[str, Any] = {
            "Bucket": self.bucket_name,
            "Key": clean_key
        }

        # Format Content-Disposition
        disposition_type = "inline" if inline else "attachment"
        if client_filename:
            safe_filename = os.path.basename(client_filename).replace('"', '')
            params["ResponseContentDisposition"] = f'{disposition_type}; filename="{safe_filename}"'
        else:
            params["ResponseContentDisposition"] = disposition_type

        try:
            url = client.generate_presigned_url(
                ClientMethod="get_object",
                Params=params,
                ExpiresIn=expires_in
            )
            return url
        except ClientError as e:
            logger.error(f"Failed to generate pre-signed URL for {clean_key}: {e}")
            raise

    def file_exists(self, s3_key: str) -> bool:
        """Checks if an object exists in S3 via head_object, with in-memory caching."""
        if not s3_key:
            return False
        clean_key = s3_key.replace("\\", "/").lstrip("/")
        if clean_key in self._exists_cache:
            return self._exists_cache[clean_key]

        from botocore.exceptions import NoCredentialsError, PartialCredentialsError
        try:
            client = self._get_client()
            client.head_object(Bucket=self.bucket_name, Key=clean_key)
            self._exists_cache[clean_key] = True
            return True
        except (NoCredentialsError, PartialCredentialsError):
            logger.warning("AWS credentials not configured on host; S3 existence check returning False.")
            return False
        except ClientError as e:
            error_code = e.response.get("Error", {}).get("Code", "")
            if error_code in ("404", "NoSuchKey", "NotFound"):
                self._exists_cache[clean_key] = False
                return False
            logger.warning(f"S3 head_object returned code {error_code} for {clean_key}: {e}")
            return False

    def get_bucket_storage_stats(self, force_refresh: bool = False) -> Dict[str, Any]:
        """
        Calculates real-time storage metrics from actual S3 objects.
        Results are cached in memory for 30s to prevent excessive API load.
        """
        now = time.time()
        quota_bytes = getattr(settings, "S3_STORAGE_QUOTA_BYTES", None)

        if not force_refresh and self._stats_cache and (now - self._stats_cached_time < 30.0):
            if self._stats_cache.get("quota_bytes") != quota_bytes:
                self._stats_cache["quota_bytes"] = quota_bytes
                if quota_bytes and quota_bytes > 0:
                    self._stats_cache["quota_bytes_formatted"] = format_bytes(quota_bytes)
                    tot = self._stats_cache.get("total_bytes", 0)
                    self._stats_cache["used_percent"] = round((tot / quota_bytes) * 100, 2)
                    rem = max(0, quota_bytes - tot)
                    self._stats_cache["remaining_bytes"] = rem
                    self._stats_cache["remaining_bytes_formatted"] = format_bytes(rem)
                else:
                    self._stats_cache["quota_bytes_formatted"] = None
                    self._stats_cache["used_percent"] = None
                    self._stats_cache["remaining_bytes"] = None
                    self._stats_cache["remaining_bytes_formatted"] = None
            return self._stats_cache

        from botocore.exceptions import NoCredentialsError, PartialCredentialsError

        stats: Dict[str, Any] = {
            "bucket": self.bucket_name,
            "region": self.region_name,
            "status": "disconnected",
            "error": None,
            "total_bytes": 0,
            "total_bytes_formatted": "0 B",
            "total_objects": 0,
            "quota_bytes": getattr(settings, "S3_STORAGE_QUOTA_BYTES", None),
            "quota_bytes_formatted": None,
            "used_percent": None,
            "remaining_bytes": None,
            "remaining_bytes_formatted": None,
            "top_folders": [],
            "last_refreshed": datetime.now(timezone.utc).isoformat()
        }

        quota_bytes = getattr(settings, "S3_STORAGE_QUOTA_BYTES", None)
        if quota_bytes and quota_bytes > 0:
            stats["quota_bytes_formatted"] = format_bytes(quota_bytes)

        try:
            client = self._get_client()
            client.head_bucket(Bucket=self.bucket_name)
            stats["status"] = "connected"

            paginator = client.get_paginator("list_objects_v2")
            total_bytes = 0
            total_objects = 0
            folder_stats: Dict[str, Dict[str, int]] = {}

            for page in paginator.paginate(Bucket=self.bucket_name):
                contents = page.get("Contents", [])
                for obj in contents:
                    sz = obj.get("Size", 0)
                    total_bytes += sz
                    total_objects += 1

                    k = obj.get("Key", "")
                    first_slash = k.find("/")
                    top_f = k[:first_slash + 1] if first_slash != -1 else "Root Files"
                    if top_f not in folder_stats:
                        folder_stats[top_f] = {"count": 0, "bytes": 0}
                    folder_stats[top_f]["count"] += 1
                    folder_stats[top_f]["bytes"] += sz

            stats["total_bytes"] = total_bytes
            stats["total_bytes_formatted"] = format_bytes(total_bytes)
            stats["total_objects"] = total_objects

            if quota_bytes and quota_bytes > 0:
                stats["used_percent"] = round((total_bytes / quota_bytes) * 100, 2)
                rem = max(0, quota_bytes - total_bytes)
                stats["remaining_bytes"] = rem
                stats["remaining_bytes_formatted"] = format_bytes(rem)

            top_folders_list = []
            for folder_name, data in sorted(folder_stats.items(), key=lambda item: item[1]["bytes"], reverse=True):
                top_folders_list.append({
                    "folder": folder_name,
                    "count": data["count"],
                    "bytes": data["bytes"],
                    "bytes_formatted": format_bytes(data["bytes"])
                })
            stats["top_folders"] = top_folders_list

            self._stats_cache = stats
            self._stats_cached_time = now
            return stats

        except (NoCredentialsError, PartialCredentialsError) as e:
            stats["status"] = "unconfigured"
            stats["error"] = "AWS credentials not located on host."
            return stats
        except ClientError as e:
            err_code = e.response.get("Error", {}).get("Code", "Error")
            stats["status"] = "error"
            stats["error"] = f"AWS S3 error ({err_code}): {str(e)}"
            return stats
        except Exception as e:
            stats["status"] = "error"
            stats["error"] = f"Unexpected S3 connection error: {str(e)}"
            return stats

    def explore_bucket(
        self,
        prefix: str = "",
        delimiter: str = "/",
        continuation_token: Optional[str] = None,
        max_keys: int = 50,
        search: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Hierarchical file and virtual folder navigation for S3 bucket.
        Parses CommonPrefixes as folders and Contents as files.
        """
        clean_prefix = prefix.replace("\\", "/").lstrip("/")
        if clean_prefix and not clean_prefix.endswith("/") and not search:
            clean_prefix += "/"

        # Breadcrumbs construction
        breadcrumbs = [{"name": "Root (Bucket)", "prefix": ""}]
        if clean_prefix:
            parts = [p for p in clean_prefix.strip("/").split("/") if p]
            accum = ""
            for part in parts:
                accum += f"{part}/"
                breadcrumbs.append({"name": part, "prefix": accum})

        client = self._get_client()

        params: Dict[str, Any] = {
            "Bucket": self.bucket_name,
            "Prefix": clean_prefix,
            "Delimiter": delimiter,
            "MaxKeys": max(1, min(max_keys, 200))
        }
        if continuation_token:
            params["ContinuationToken"] = continuation_token

        try:
            response = client.list_objects_v2(**params)
        except Exception as e:
            logger.error(f"S3 explore_bucket list failed for prefix '{clean_prefix}': {e}")
            return {
                "prefix": clean_prefix,
                "current_folder": os.path.basename(clean_prefix.rstrip("/")) or "Root",
                "breadcrumbs": breadcrumbs,
                "folders": [],
                "files": [],
                "is_truncated": False,
                "next_continuation_token": None,
                "error": str(e)
            }

        # Subfolders from CommonPrefixes
        folders = []
        for cp in response.get("CommonPrefixes", []):
            full_pfx = cp.get("Prefix", "")
            sub_name = full_pfx[len(clean_prefix):].strip("/")
            if not sub_name:
                continue
            if search and search.lower() not in sub_name.lower():
                continue
            folders.append({
                "name": sub_name,
                "prefix": full_pfx,
                "type": "folder"
            })

        # Files from Contents
        files = []
        for obj in response.get("Contents", []):
            key = obj.get("Key", "")
            # Exclude directory marker itself
            if key == clean_prefix or key.endswith("/"):
                continue

            fname = os.path.basename(key)
            if search and search.lower() not in fname.lower():
                continue

            sz = obj.get("Size", 0)
            lm = obj.get("LastModified")
            sc = obj.get("StorageClass", "STANDARD")

            ext = fname.rsplit(".", 1)[-1].lower() if "." in fname else ""
            if ext == "pdf":
                f_type = "pdf"
            elif ext in ("png", "jpg", "jpeg", "gif", "webp", "svg"):
                f_type = "image"
            elif ext in ("csv", "xlsx", "xls"):
                f_type = "data"
            elif ext in ("txt", "log", "json"):
                f_type = "text"
            else:
                f_type = "file"

            # Formatted IST date
            lm_formatted = lm.strftime("%d %b %Y, %I:%M %p UTC") if lm else "—"

            files.append({
                "key": key,
                "filename": fname,
                "size": sz,
                "size_formatted": format_bytes(sz),
                "last_modified": lm.isoformat() if lm else None,
                "last_modified_formatted": lm_formatted,
                "storage_class": sc,
                "type": f_type
            })

        return {
            "prefix": clean_prefix,
            "current_folder": os.path.basename(clean_prefix.rstrip("/")) or "Root",
            "breadcrumbs": breadcrumbs,
            "folders": folders,
            "files": files,
            "is_truncated": response.get("IsTruncated", False),
            "next_continuation_token": response.get("NextContinuationToken"),
            "key_count": response.get("KeyCount", len(folders) + len(files)),
            "error": None
        }



# Global S3 service instance
s3_service = S3StorageService()

