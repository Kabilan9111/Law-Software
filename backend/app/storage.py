import os
import shutil
from abc import ABC, abstractmethod
from pathlib import Path
from typing import BinaryIO, Union
from backend.app.config import settings

class StorageProvider(ABC):
    @abstractmethod
    def save_file(self, content: Union[bytes, BinaryIO], relative_path: str) -> str:
        """Saves file content to relative storage path and returns storage key."""
        pass

    @abstractmethod
    def get_file_path(self, storage_key: str) -> Path:
        """Returns absolute path on disk for secure file streaming."""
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


# Global storage instance
storage: StorageProvider = LocalStorageProvider()
