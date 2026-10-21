from pathlib import Path
from backend.tests.sample_generator import create_synthetic_pdf

demo_dir = Path("demo_samples")
demo_dir.mkdir(exist_ok=True)

# 1. 14-page multi-case standard legal bundle (starting at 301)
spec_standard = [
    # Case 301 (p1-3)
    {"header_marker": "HDFC 2y83=02774 - 301", "body_text": "COMMERCIAL CLAIM STATEMENT - CASE 301. Filed pursuant to section 12 arbitration agreements."},
    {"body_text": "Annexure A-1: Financial schedules and principal ledger balance for Case 301."},
    {"body_text": "Verification affidavit duly affirmed by authorized representative for Case 301."},

    # Case 302 (p4-7)
    {"header_marker": "HDFC 2y83=02774 - 302", "body_text": "ORIGINAL PETITION - CASE 302. Notice of appearance and statement of defense."},
    {"body_text": "Exhibit B-1: Certified bank reconciliation statements for Case 302."},
    {"body_text": "Witness summary and evidentiary chronology for Case 302."},
    {"body_text": "Closing prayer and formal submission for Case 302."},

    # Case 303 (p8-9)
    {"header_marker": "HDFC 2y83=02774 - 303", "body_text": "INTERLOCUTORY MOTION - CASE 303. Application for preservation of assets."},
    {"body_text": "Supporting memorandum of legal authorities for Case 303."},

    # Case 304 (p10-12)
    {"header_marker": "HDFC 2y83=02774 - 304", "body_text": "SETTLEMENT AGREEMENT - CASE 304. Terms of consent and schedule of disbursement."},
    {"body_text": "Escrow account verification details for Case 304."},
    {"body_text": "Signatures of parties and attestation witnesses for Case 304."},

    # Case 305 (p13-14)
    {"header_marker": "HDFC 2y83=02774 - 305", "body_text": "FINAL DECREE AND JUDGMENT - CASE 305. Satisfaction of claims and record closure."},
    {"body_text": "Final certification seal and court registrar endorsement for Case 305."}
]

create_synthetic_pdf(spec_standard, str(demo_dir / "sample_bulk_cases_301_305.pdf"))
print("Generated demo_samples/sample_bulk_cases_301_305.pdf (14 pages, 5 cases starting at 301)")
