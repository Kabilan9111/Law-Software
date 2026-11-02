import io
import os
import pytest
from pathlib import Path
from unittest.mock import MagicMock, patch
from botocore.stub import Stubber

from backend.app.config import settings
from backend.app.s3_service import S3StorageService
from backend.app.storage import S3StorageProvider, LocalStorageProvider


@pytest.fixture
def mock_s3_service():
    """Returns an S3StorageService with a botocore Stubber for deterministic testing."""
    service = S3StorageService(
        bucket_name="lexflow-ggs-associates-documents-090369079963-ap-south-2-an",
        region_name="ap-south-2"
    )
    client = service._get_client()
    stubber = Stubber(client)
    stubber.activate()
    yield service, stubber, client
    stubber.deactivate()


def test_s3_upload_dummy_pdf(mock_s3_service):
    """Verify S3 upload with AES256 encryption."""
    service, stubber, _ = mock_s3_service
    dummy_bytes = b"%PDF-1.4 dummy legal test file content"
    s3_key = "test_uploads/dummy_doc_01.pdf"

    expected_params = {
        "Bucket": service.bucket_name,
        "Key": s3_key,
        "Body": dummy_bytes,
        "ContentType": "application/pdf",
        "ServerSideEncryption": "AES256"
    }
    stubber.add_response("put_object", {}, expected_params)

    res_key = service.upload_file(dummy_bytes, s3_key)
    assert res_key == s3_key
    stubber.assert_no_pending_responses()


def test_s3_file_exists(mock_s3_service):
    """Verify S3 file existence check via head_object."""
    service, stubber, _ = mock_s3_service
    s3_key = "test_uploads/dummy_doc_01.pdf"

    # 1. Existing file
    stubber.add_response(
        "head_object",
        {"ContentLength": 1234, "ContentType": "application/pdf"},
        {"Bucket": service.bucket_name, "Key": s3_key}
    )
    assert service.file_exists(s3_key) is True

    # 2. Non-existent file (404)
    stubber.add_client_error(
        "head_object",
        service_error_code="404",
        service_message="Not Found",
        expected_params={"Bucket": service.bucket_name, "Key": "nonexistent.pdf"}
    )
    assert service.file_exists("nonexistent.pdf") is False
    stubber.assert_no_pending_responses()


def test_s3_download_bytes(mock_s3_service):
    """Verify downloading file bytes from S3."""
    service, stubber, _ = mock_s3_service
    dummy_bytes = b"%PDF-1.4 downloaded legal test file"
    s3_key = "test_uploads/dummy_download.pdf"

    from botocore.response import StreamingBody
    body_stream = StreamingBody(io.BytesIO(dummy_bytes), len(dummy_bytes))

    stubber.add_response(
        "get_object",
        {"Body": body_stream, "ContentLength": len(dummy_bytes)},
        {"Bucket": service.bucket_name, "Key": s3_key}
    )

    downloaded = service.download_file_bytes(s3_key)
    assert downloaded == dummy_bytes
    stubber.assert_no_pending_responses()


def test_s3_delete_test_file(mock_s3_service):
    """Verify S3 object deletion."""
    service, stubber, _ = mock_s3_service
    s3_key = "test_uploads/temporary_test_delete.pdf"

    stubber.add_response(
        "delete_object",
        {},
        {"Bucket": service.bucket_name, "Key": s3_key}
    )

    deleted = service.delete_file(s3_key)
    assert deleted is True
    stubber.assert_no_pending_responses()


def test_s3_list_objects(mock_s3_service):
    """Verify S3 object listing with prefix."""
    service, stubber, _ = mock_s3_service
    prefix = "test_uploads/"

    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)

    stubber.add_response(
        "list_objects_v2",
        {
            "Contents": [
                {
                    "Key": "test_uploads/doc_01.pdf",
                    "Size": 2048,
                    "LastModified": now,
                    "StorageClass": "STANDARD"
                },
                {
                    "Key": "test_uploads/doc_02.pdf",
                    "Size": 4096,
                    "LastModified": now,
                    "StorageClass": "STANDARD"
                }
            ]
        },
        {"Bucket": service.bucket_name, "Prefix": prefix, "MaxKeys": 1000}
    )

    items = service.list_objects(prefix=prefix)
    assert len(items) == 2
    assert items[0]["key"] == "test_uploads/doc_01.pdf"
    assert items[0]["size"] == 2048
    stubber.assert_no_pending_responses()


def test_s3_presigned_url_generation():
    """Verify generating pre-signed URLs with inline and attachment disposition."""
    service = S3StorageService(
        bucket_name="lexflow-ggs-associates-documents-090369079963-ap-south-2-an",
        region_name="ap-south-2"
    )

    # Pre-signed URLs are generated client-side using SigV4 without network calls
    with patch.object(service._get_client(), "generate_presigned_url", return_value="https://s3.ap-south-2.amazonaws.com/test?sig=xyz") as mock_gen:
        # Attachment download URL
        dl_url = service.generate_presigned_url("split_cases/job1/case_301.pdf", client_filename="Case_301.pdf", inline=False)
        assert dl_url == "https://s3.ap-south-2.amazonaws.com/test?sig=xyz"
        mock_gen.assert_called_with(
            ClientMethod="get_object",
            Params={
                "Bucket": "lexflow-ggs-associates-documents-090369079963-ap-south-2-an",
                "Key": "split_cases/job1/case_301.pdf",
                "ResponseContentDisposition": 'attachment; filename="Case_301.pdf"'
            },
            ExpiresIn=3600
        )

        # Inline view URL
        view_url = service.generate_presigned_url("split_cases/job1/case_301.pdf", inline=True)
        assert view_url == "https://s3.ap-south-2.amazonaws.com/test?sig=xyz"


def test_s3_storage_provider_local_compatibility(tmp_path):
    """
    Verify S3StorageProvider maintains 100% backward compatibility:
    - Existing local files in storage/ are served directly from disk.
    - S3 files are served from S3.
    """
    local_dir = tmp_path / "local_storage"
    local_dir.mkdir()
    local_provider = LocalStorageProvider(base_dir=local_dir)

    # Save a file into local storage
    local_key = local_provider.save_file(b"%PDF-1.4 existing local file", "uploads/local_01.pdf")

    mock_s3 = MagicMock()
    # S3 does not have this local file
    mock_s3.file_exists.return_value = False

    provider = S3StorageProvider(s3_service=mock_s3, local_provider=local_provider)

    # 1. File exists checks local storage if not in S3
    assert provider.file_exists(local_key) is True

    # 2. Get file path returns the physical local file on disk
    path = provider.get_file_path(local_key)
    assert path.is_file()
    assert path.read_bytes() == b"%PDF-1.4 existing local file"

    # 3. Get file bytes returns local file bytes
    assert provider.get_file_bytes(local_key) == b"%PDF-1.4 existing local file"


def test_s3_storage_provider_s3_priority(tmp_path):
    """Verify S3StorageProvider serves from S3 when file exists in S3."""
    local_provider = LocalStorageProvider(base_dir=tmp_path)
    mock_s3 = MagicMock()
    mock_s3.file_exists.side_effect = lambda k: k == "split_cases/s3_doc.pdf"
    mock_s3.download_file_bytes.return_value = b"%PDF-1.4 from s3"

    provider = S3StorageProvider(s3_service=mock_s3, local_provider=local_provider)

    assert provider.file_exists("split_cases/s3_doc.pdf") is True
    assert provider.get_file_bytes("split_cases/s3_doc.pdf") == b"%PDF-1.4 from s3"
    mock_s3.download_file_bytes.assert_called_once_with("split_cases/s3_doc.pdf")

