import io
import os
import uuid
import logging
from pathlib import Path
from typing import BinaryIO, List, Dict, Any, Optional, Union
import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from backend.app.config import settings

logger = logging.getLogger("lexflow.s3")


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


# Global S3 service instance
s3_service = S3StorageService()

