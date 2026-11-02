import os
import shutil
import logging
from abc import ABC, abstractmethod
from pathlib import Path
from typing import BinaryIO, Union, Optional

from backend.app.config import settings

logger = logging.getLogger("lexflow.storage")


class StorageProvider(ABC):
    @abstractmethod
    def save_file(self, content: Union[bytes, BinaryIO], relative_path: str) -> str:
        """Saves file content to relative storage path and returns storage key."""
        pass

    @abstractmethod
    def get_file_path(self, storage_key: str) -> Path:
        """Returns absolute path on disk for secure file streaming or processing."""
        pass

    @abstractmethod
    def get_file_bytes(self, storage_key: str) -> bytes:
        """Reads file bytes from storage."""
        pass

    @abstractmethod
    def delete_file(self, storage_key: str) -> bool:
        """Deletes file if exists."""
        pass

    @abstractmethod
    def file_exists(self, storage_key: str) -> bool:
        """Checks if file exists."""
        pass

    def generate_presigned_url(
        self,
        storage_key: str,
        filename: Optional[str] = None,
        expires_in: int = 3600,
        inline: bool = False
    ) -> Optional[str]:
        """Optional pre-signed URL for cloud storage providers."""
        return None


class LocalStorageProvider(StorageProvider):
    def __init__(self, base_dir: Union[str, Path] = None):
        self.base_dir = Path(base_dir or settings.STORAGE_BASE_DIR).resolve()
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _resolve_safe_path(self, relative_path: str) -> Path:
        """Prevent directory traversal attacks by resolving and validating relative to base_dir."""
        # Normalize slashes
        clean_rel = os.path.normpath(relative_path).lstrip(r"\/")
        target_path = (self.base_dir / clean_rel).resolve()
        try:
            target_path.relative_to(self.base_dir)
        except ValueError:
            raise PermissionError("Access outside designated private storage is prohibited.")
        return target_path

    def save_file(self, content: Union[bytes, BinaryIO], relative_path: str) -> str:
        target_path = self._resolve_safe_path(relative_path)
        target_path.parent.mkdir(parents=True, exist_ok=True)

        if isinstance(content, (bytes, bytearray)):
            with open(target_path, "wb") as f:
                f.write(content)
        else:
            with open(target_path, "wb") as f:
                shutil.copyfileobj(content, f)

        # Return standardized posix relative storage key
        return target_path.relative_to(self.base_dir).as_posix()

    def get_file_path(self, storage_key: str) -> Path:
        target_path = self._resolve_safe_path(storage_key)
        if not target_path.exists():
            raise FileNotFoundError(f"Storage file not found: {storage_key}")
        return target_path

    def get_file_bytes(self, storage_key: str) -> bytes:
        path = self.get_file_path(storage_key)
        with open(path, "rb") as f:
            return f.read()

    def delete_file(self, storage_key: str) -> bool:
        try:
            path = self._resolve_safe_path(storage_key)
            if path.exists() and path.is_file():
                path.unlink()
                return True
            return False
        except Exception:
            return False

    def file_exists(self, storage_key: str) -> bool:
        try:
            path = self._resolve_safe_path(storage_key)
            return path.exists() and path.is_file()
        except Exception:
            return False


class S3StorageProvider(StorageProvider):
    """
    S3 Storage Provider backed by AWS S3 (ap-south-2 Hyderabad).
    Maintains 100% backward compatibility with existing local storage:
    - If a document exists locally in storage/, it is seamlessly served from local disk.
    - If a document exists in S3, it is served/downloaded from S3.
    - New files are saved directly to S3 with AES256 server-side encryption.
    """

    def __init__(self, s3_service=None, local_provider: Optional[LocalStorageProvider] = None):
        if s3_service is None:
            from backend.app.s3_service import s3_service as default_s3
            self.s3 = default_s3
        else:
            self.s3 = s3_service
        self.local_provider = local_provider or LocalStorageProvider()

    def save_file(self, content: Union[bytes, BinaryIO], relative_path: str) -> str:
        clean_key = relative_path.replace("\\", "/").lstrip("/")
        try:
            return self.s3.upload_file(content, clean_key)
        except Exception as e:
            from botocore.exceptions import NoCredentialsError, PartialCredentialsError
            if isinstance(e, (NoCredentialsError, PartialCredentialsError)):
                logger.warning(f"AWS credentials not configured on host. Falling back to local storage for '{clean_key}'.")
                return self.local_provider.save_file(content, relative_path)
            raise

    def file_exists(self, storage_key: str) -> bool:
        if not storage_key:
            return False
        # Backward compatibility / fast local path: check local disk first
        if self.local_provider.file_exists(storage_key):
            return True
        # Check S3
        return self.s3.file_exists(storage_key)

    def get_file_bytes(self, storage_key: str) -> bytes:
        if not storage_key:
            raise FileNotFoundError("Storage key cannot be empty.")
        # Fast local retrieval
        if self.local_provider.file_exists(storage_key):
            return self.local_provider.get_file_bytes(storage_key)
        # S3 retrieval
        if self.s3.file_exists(storage_key):
            try:
                return self.s3.download_file_bytes(storage_key)
            except Exception as e:
                logger.warning(f"Failed to fetch bytes from S3 for {storage_key}: {e}")
        raise FileNotFoundError(f"Storage file not found in local storage or S3: {storage_key}")

    def get_file_path(self, storage_key: str) -> Path:
        if not storage_key:
            raise FileNotFoundError("Storage key cannot be empty.")
        # Backward compatibility: if the file exists on local disk, return it directly!
        if self.local_provider.file_exists(storage_key):
            return self.local_provider.get_file_path(storage_key)

        # If in S3, download to temporary processing path
        if self.s3.file_exists(storage_key):
            return self.s3.download_to_temp_file(storage_key)

        raise FileNotFoundError(f"Storage file not found in S3 or local disk: {storage_key}")

    def delete_file(self, storage_key: str) -> bool:
        s3_deleted = False
        local_deleted = False
        if self.s3.file_exists(storage_key):
            s3_deleted = self.s3.delete_file(storage_key)
        if self.local_provider.file_exists(storage_key):
            local_deleted = self.local_provider.delete_file(storage_key)
        return s3_deleted or local_deleted

    def generate_presigned_url(
        self,
        storage_key: str,
        filename: Optional[str] = None,
        expires_in: int = 3600,
        inline: bool = False
    ) -> Optional[str]:
        if self.s3.file_exists(storage_key):
            return self.s3.generate_presigned_url(
                s3_key=storage_key,
                client_filename=filename,
                expires_in=expires_in,
                inline=inline
            )
        return None


def get_storage_provider() -> StorageProvider:
    if getattr(settings, "AWS_S3_BUCKET", None):
        try:
            return S3StorageProvider()
        except Exception as e:
            logger.warning(f"Could not initialize S3StorageProvider, falling back to LocalStorageProvider: {e}")
            return LocalStorageProvider()
    return LocalStorageProvider()


# Global storage instance
storage: StorageProvider = get_storage_provider()
