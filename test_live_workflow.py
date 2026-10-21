import time
import httpx

client = httpx.Client(base_url="http://127.0.0.1:8000")

# Step 1: Upload demo file
with open("demo_samples/sample_bulk_cases_301_305.pdf", "rb") as f:
    files = {"file": ("sample_bulk_cases_301_305.pdf", f.read(), "application/pdf")}
    upload_res = client.post("/api/pdf-jobs", files=files)

print("Upload Status:", upload_res.status_code)
job = upload_res.json()
job_id = job["id"]
print("Job Created:", job_id, "Pages:", job["total_pages"])

# Step 2: Poll until ready
for _ in range(15):
    time.sleep(1)
    status_res = client.get(f"/api/pdf-jobs/{job_id}")
    job = status_res.json()
    print(f"Status: {job['status']} ({job['progress_percent']}%) - {job['current_stage']}")
    if job["status"] in ["ready_to_split", "needs_review", "completed", "failed"]:
        break

# Step 3: Check detected cases
cases_res = client.get(f"/api/pdf-jobs/{job_id}/cases")
cases = cases_res.json()
print(f"\nDetected {len(cases)} cases:")
for c in cases:
    print(f"  * Case {c['sequence_number']}: Pages {c['start_page']}–{c['end_page']} ({c['total_pages']} pp) [{c['confidence_status']}]")

# Step 4: Confirm boundaries
conf_res = client.post(f"/api/pdf-jobs/{job_id}/confirm")
print("\nConfirmation:", conf_res.status_code, conf_res.json()["message"])

# Step 5: Split
split_res = client.post(f"/api/pdf-jobs/{job_id}/split")
print("Split Triggered:", split_res.status_code)

for _ in range(15):
    time.sleep(1)
    status_res = client.get(f"/api/pdf-jobs/{job_id}")
    job = status_res.json()
    print(f"Splitting Status: {job['status']} ({job['progress_percent']}%) - {job['current_stage']}")
    if job["status"] in ["completed", "failed"]:
        break

# Step 6: Verify Documents & Links
docs_res = client.get(f"/api/documents?job_id={job_id}")
docs = docs_res.json()
print(f"\nGenerated {len(docs)} documents:")
for d in docs:
    tok = d["active_token"]
    print(f"  * {d['case_reference']} - Case {d['sequence_number']} (p{d['start_page']}-{d['end_page']}):")
    print(f"    View Link: {tok['view_url']}")
    
    # Test link validity
    token_str = tok["token"]
    link_test = client.get(f"/d/{token_str}?raw=1")
    assert link_test.status_code == 200, f"Link failed with {link_test.status_code}"
    assert link_test.headers["content-type"] == "application/pdf"
    assert link_test.content.startswith(b"%PDF-")

print("\nALL SECURE ACCESS LINKS TESTED AND VERIFIED SUCCESSFULLY!")
