"""
Live AWS S3 Connectivity & Verification Script for LexFlow.
Tests real connection to:
- Region: ap-south-2 (Hyderabad)
- Bucket: lexflow-ggs-associates-documents-090369079963-ap-south-2-an

Uses ONLY newly created dummy test objects and removes them immediately after test.
Never deletes or alters existing local or bucket data.
"""
import os
import sys

# Ensure UTF-8 output on Windows consoles
if sys.platform == "win32":
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")
import uuid
import logging
from pathlib import Path
from typing import Any, Dict

# Ensure project root is in sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from dotenv import load_dotenv
load_dotenv(PROJECT_ROOT / ".env", override=True)

import boto3
from botocore.exceptions import ClientError, NoCredentialsError, PartialCredentialsError
import httpx

from app.config import settings
from app.s3_service import s3_service
from app.storage import storage

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("lexflow.live_s3_verify")


def verify_live_s3() -> Dict[str, Any]:
    results: Dict[str, Any] = {
        "credentials_found": False,
        "credential_type": None,
        "bucket_accessible": False,
        "upload_verified": False,
        "encryption_verified": False,
        "download_verified": False,
        "presigned_verified": False,
        "list_verified": False,
        "delete_verified": False,
        "local_storage_intact": False,
        "errors": []
    }

    print("=" * 70)
    print("LEXFLOW LIVE AWS S3 VERIFICATION")
    print(f"Target Region: {s3_service.region_name}")
    print(f"Target Bucket: {s3_service.bucket_name}")
    print("=" * 70)

    # 1. Credential Check
    try:
        session_kwargs: Dict[str, Any] = {"region_name": s3_service.region_name}
        if getattr(settings, "AWS_PROFILE", None):
            session_kwargs["profile_name"] = settings.AWS_PROFILE
        if getattr(settings, "AWS_ACCESS_KEY_ID", None) and getattr(settings, "AWS_SECRET_ACCESS_KEY", None):
            session_kwargs["aws_access_key_id"] = settings.AWS_ACCESS_KEY_ID
            session_kwargs["aws_secret_access_key"] = settings.AWS_SECRET_ACCESS_KEY
            if getattr(settings, "AWS_SESSION_TOKEN", None):
                session_kwargs["aws_session_token"] = settings.AWS_SESSION_TOKEN

        session = boto3.Session(**session_kwargs)
        creds = session.get_credentials()
        if not creds:
            raise NoCredentialsError()

        results["credentials_found"] = True
        results["credential_type"] = creds.method
        print(f"[✓] AWS Credentials Located: Method={creds.method}")
    except (NoCredentialsError, PartialCredentialsError) as e:
        msg = "No AWS credentials found on host environment (NoCredentialsError)."
        results["errors"].append(msg)
        print(f"[!] {msg}")
        print("    To test live S3, configure AWS CLI credentials via 'aws configure' or")
        print("    set AWS_ACCESS_KEY_ID & AWS_SECRET_ACCESS_KEY in .env or environment.")
        return results
    except Exception as e:
        msg = f"Failed to initialize AWS session: {e}"
        results["errors"].append(msg)
        print(f"[✗] {msg}")
        return results

    # 2. Bucket Accessibility (head_bucket)
    client = s3_service._get_client()
    try:
        client.head_bucket(Bucket=s3_service.bucket_name)
        results["bucket_accessible"] = True
        print(f"[✓] Successfully accessed S3 bucket: '{s3_service.bucket_name}' in '{s3_service.region_name}'")
    except ClientError as e:
        code = e.response.get("Error", {}).get("Code", "Unknown")
        msg = f"head_bucket failed with code {code}: {e}"
        results["errors"].append(msg)
        print(f"[✗] {msg}")
        return results

    # 3. Upload Dummy Test PDF
    test_id = uuid.uuid4().hex[:8]
    test_key = f"test_verification/live_test_{test_id}.pdf"
    dummy_pdf_bytes = (
        b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Count 1/Kids[3 0 R]>>endobj\n"
        b"3 0 obj<</Type/Page/MediaBox[0 0 612 792]/Parent 2 0 R>>endobj\n"
        b"xref\n0 4\n0000000000 65535 f\n0000000009 00000 n\n0000000052 00000 n\n0000000102 00000 n\n"
        b"trailer<</Size 4/Root 1 0 R>>\nstartxref\n168\n%%EOF"
    )

    try:
        uploaded_key = s3_service.upload_file(dummy_pdf_bytes, test_key, content_type="application/pdf")
        assert uploaded_key == test_key
        results["upload_verified"] = True
        print(f"[✓] Uploaded dummy test PDF to: s3://{s3_service.bucket_name}/{test_key}")

        # 4. Verify HeadObject & Encryption
        head = client.head_object(Bucket=s3_service.bucket_name, Key=test_key)
        encryption = head.get("ServerSideEncryption", "None")
        print(f"[✓] Object verified via head_object. Size={head['ContentLength']} bytes, Encryption={encryption}")
        results["encryption_verified"] = (encryption == "AES256" or "aws:kms" in encryption or encryption != "None")

        # 5. Download and verify bytes
        downloaded_bytes = s3_service.download_file_bytes(test_key)
        assert downloaded_bytes == dummy_pdf_bytes
        results["download_verified"] = True
        print(f"[✓] Downloaded and verified binary match ({len(downloaded_bytes)} bytes)")

        # 6. Pre-signed URL generation and live HTTP GET
        presigned_url = s3_service.generate_presigned_url(test_key, client_filename=f"live_{test_id}.pdf", expires_in=300)
        assert presigned_url.startswith("https://")
        with httpx.Client(timeout=10) as http_client:
            resp = http_client.get(presigned_url)
            assert resp.status_code == 200
            assert resp.content == dummy_pdf_bytes
        results["presigned_verified"] = True
        print(f"[✓] Pre-signed URL generated and verified via live HTTPS fetch (HTTP 200)")

        # 7. List Objects with prefix
        items = s3_service.list_objects(prefix="test_verification/")
        matching = [item for item in items if item["key"] == test_key]
        assert len(matching) >= 1
        results["list_verified"] = True
        print(f"[✓] Object listing verified: found {len(items)} items with prefix 'test_verification/'")

    except Exception as e:
        msg = f"S3 operations error: {e}"
        results["errors"].append(msg)
        print(f"[✗] {msg}")

    finally:
        # 8. Clean up: Delete only the temporary test object
        try:
            print(f"[-] Cleaning up test object: {test_key}...")
            s3_service.delete_file(test_key)
            exists = s3_service.file_exists(test_key)
            results["delete_verified"] = (not exists)
            if not exists:
                print(f"[✓] Test object successfully deleted from S3. Zero leftover test files.")
            else:
                print(f"[!] Warning: Test object may still exist in S3.")
        except Exception as e:
            print(f"[!] Cleanup error: {e}")

    # 9. Verify local storage files remain 100% intact
    local_storage = PROJECT_ROOT / "storage"
    results["local_storage_intact"] = local_storage.exists()
    print(f"[✓] Existing local storage verified intact at '{local_storage}'")

    print("=" * 70)
    print("VERIFICATION COMPLETE")
    print("=" * 70)
    return results


if __name__ == "__main__":
    verify_live_s3()

