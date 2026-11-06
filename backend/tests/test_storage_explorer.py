import pytest
from unittest.mock import patch, MagicMock
from fastapi.testclient import TestClient

from backend.app.main import app
from backend.app.s3_service import format_bytes, S3StorageService
from backend.app.config import settings


@pytest.fixture
def client():
    return TestClient(app)


def test_format_bytes():
    assert format_bytes(0) == "0 B"
    assert format_bytes(512) == "512 B"
    assert format_bytes(1024) == "1.0 KB"
    assert format_bytes(1024 * 1024) == "1.00 MB"
    assert format_bytes(1024 * 1024 * 1024) == "1.00 GB"
    assert format_bytes(2500000000) == "2.33 GB"


def test_s3_storage_stats_endpoint(client):
    res = client.get("/api/storage/s3/stats")
    assert res.status_code == 200
    data = res.json()
    assert "bucket" in data
    assert "region" in data
    assert "status" in data
    assert "total_bytes" in data
    assert "total_bytes_formatted" in data
    assert "total_objects" in data
    assert "top_folders" in data
    assert data["region"] == "ap-south-2"
    assert data["bucket"] == settings.AWS_S3_BUCKET


def test_s3_storage_objects_root_listing(client):
    res = client.get("/api/storage/s3/objects")
    assert res.status_code == 200
    data = res.json()
    assert "breadcrumbs" in data
    assert len(data["breadcrumbs"]) == 1
    assert data["breadcrumbs"][0]["name"] == "Root (Bucket)"
    assert "folders" in data
    assert "files" in data
    folder_names = [f["name"] for f in data["folders"]]
    assert "split_cases" in folder_names or "uploads" in folder_names


def test_s3_storage_objects_subfolder_listing(client):
    res = client.get("/api/storage/s3/objects?prefix=split_cases/")
    assert res.status_code == 200
    data = res.json()
    assert "breadcrumbs" in data
    assert len(data["breadcrumbs"]) == 2
    assert data["breadcrumbs"][1]["name"] == "split_cases"
    assert "folders" in data


def test_s3_storage_presigned_url_valid_and_invalid(client):
    # Invalid key
    res_404 = client.get("/api/storage/s3/presigned-url?key=non_existent_folder_or_file_999999.pdf")
    assert res_404.status_code == 404

    # Valid key
    objs_res = client.get("/api/storage/s3/objects?prefix=split_cases/185e187f-7e30-4e61-954f-075dd2ce93fc/")
    if objs_res.status_code == 200 and objs_res.json()["files"]:
        test_key = objs_res.json()["files"][0]["key"]
        res_ok = client.get(f"/api/storage/s3/presigned-url?key={test_key}&inline=true")
        assert res_ok.status_code == 200
        url_data = res_ok.json()
        assert url_data["key"] == test_key
        assert url_data["url"].startswith("https://")
        assert "X-Amz-Signature" in url_data["url"] or "X-Amz-Algorithm" in url_data["url"]


def test_s3_storage_quota_calculation():
    service = S3StorageService(bucket_name="mock-bucket", region_name="ap-south-2")
    service._client = MagicMock()
    service._client.head_bucket.return_value = {}

    paginator_mock = MagicMock()
    paginator_mock.paginate.return_value = [
        {
            "Contents": [
                {"Key": "uploads/doc1.pdf", "Size": 1024 * 1024 * 100},  # 100 MB
                {"Key": "split_cases/c1.pdf", "Size": 1024 * 1024 * 150}  # 150 MB
            ]
        }
    ]
    service._client.get_paginator.return_value = paginator_mock

    # Mock quota setting as 1 GB (1024 * 1024 * 1024)
    with patch.object(settings, "S3_STORAGE_QUOTA_BYTES", 1024 * 1024 * 1024):
        stats = service.get_bucket_storage_stats(force_refresh=True)
        assert stats["status"] == "connected"
        assert stats["total_objects"] == 2
        assert stats["total_bytes"] == 250 * 1024 * 1024  # 250 MB
        assert stats["used_percent"] == 24.41
        assert stats["quota_bytes_formatted"] == "1.00 GB"
        assert stats["remaining_bytes"] == (1024 - 250) * 1024 * 1024

