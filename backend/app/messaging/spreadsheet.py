import io
import re
import csv
import logging
from pathlib import Path
from typing import List, Dict, Any, Tuple, Optional
import openpyxl

logger = logging.getLogger("lexflow.messaging.spreadsheet")

# RFC 5322 simplified but practical email validation regex
EMAIL_REGEX = re.compile(
    r"^[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)+$"
)

# International E.164 phone regex (+ followed by 7 to 15 digits)
E164_REGEX = re.compile(r"^\+[1-9]\d{6,14}$")

COMMON_SALUTATIONS = {
    "mr", "mr.", "mrs", "mrs.", "ms", "ms.", "miss", "dr", "dr.", 
    "adv", "adv.", "advocate", "prof", "prof.", "shri", "smt", "smt.",
    "hon", "hon.", "justice", "sir", "madam"
}


def sanitize_formula_injection(value: Any) -> str:
    """
    Prevent Spreadsheet Formula Injection (CSV/Excel Formula Injection).
    If a string starts with =, +, -, @, or tab/CR, prepend an apostrophe.
    """
    if value is None:
        return ""
    val_str = str(value).strip()
    if val_str and val_str[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + val_str
    return val_str


def normalize_phone_number(raw_phone: Any, default_country_code: str = "+91") -> Tuple[Optional[str], Optional[str]]:
    """
    Normalizes a raw phone number into strict E.164 international format (+[country_code][number]).
    Returns: (normalized_phone, error_reason)
    """
    if raw_phone is None:
        return None, "Phone number is empty"
    
    val = str(raw_phone).strip()
    if not val:
        return None, "Phone number is empty"

    # Remove non-digits except leading '+'
    has_leading_plus = val.startswith("+")
    digits_only = re.sub(r"\D", "", val)
    
    if not digits_only:
        return None, "Phone number contains no numeric digits"

    if has_leading_plus:
        candidate = f"+{digits_only}"
    else:
        # If user entered 10 digits without country code, prepend default country code (e.g. +91 or +1)
        clean_code = "+" + re.sub(r"\D", "", default_country_code)
        if len(digits_only) == 10:
            candidate = f"{clean_code}{digits_only}"
        elif len(digits_only) in (11, 12, 13) and digits_only.startswith(re.sub(r"\D", "", default_country_code)):
            candidate = f"+{digits_only}"
        else:
            candidate = f"+{digits_only}"

    if not E164_REGEX.match(candidate):
        return None, f"Invalid international E.164 format ({candidate}). Expected +[CountryCode][Number]"

    return candidate, None


def validate_email_address(raw_email: Any) -> Tuple[Optional[str], Optional[str]]:
    """
    Validates email format and normalizes to lowercase.
    Returns: (normalized_email, error_reason)
    """
    if raw_email is None:
        return None, "Email address is empty"
    
    val = str(raw_email).strip().lower()
    if not val:
        return None, "Email address is empty"

    if len(val) > 254:
        return None, "Email address exceeds maximum length of 254 characters"

    if not EMAIL_REGEX.match(val):
        return None, f"Invalid email format: '{val}'"

    return val, None


def auto_guess_column_mapping(columns: List[str]) -> Dict[str, Optional[str]]:
    """
    Intelligently suggests column mappings for Name, Email, Phone, and Salutation
    based on fuzzy matching of header names.
    """
    mapping: Dict[str, Optional[str]] = {
        "name_col": "",
        "email_col": None,
        "phone_col": None,
        "salutation_col": None,
        "case_ref_col": None,
    }

    cols_lower = {col: col.lower().strip().replace("_", " ").replace("-", " ") for col in columns}

    # Name patterns
    for col, lower in cols_lower.items():
        if any(k in lower for k in ["full name", "client name", "customer name", "recipient name", "party name"]):
            mapping["name_col"] = col
            break
    if not mapping["name_col"]:
        for col, lower in cols_lower.items():
            if lower == "name" or "name" in lower:
                mapping["name_col"] = col
                break

    # Email patterns
    for col, lower in cols_lower.items():
        if any(k in lower for k in ["email", "e-mail", "mail address", "email id"]):
            mapping["email_col"] = col
            break

    # Phone patterns
    for col, lower in cols_lower.items():
        if any(k in lower for k in ["mobile", "phone", "whatsapp", "cell", "contact number", "contact"]):
            mapping["phone_col"] = col
            break

    # Salutation patterns
    for col, lower in cols_lower.items():
        if any(k in lower for k in ["salutation", "title", "prefix", "honorific"]):
            mapping["salutation_col"] = col
            break

    # Optional case number / reference patterns
    for col, lower in cols_lower.items():
        if any(k in lower for k in ["case no", "case number", "case ref", "loan no", "loan account", "arb no", "reference"]):
            mapping["case_ref_col"] = col
            break

    # Fallback for name_col if still empty: choose first column
    if not mapping["name_col"] and columns:
        mapping["name_col"] = columns[0]

    return mapping


def read_spreadsheet_headers_and_sample(file_path: Path, max_sample_rows: int = 10) -> Tuple[List[str], int, List[Dict[str, Any]]]:
    """
    Parses a spreadsheet (.xlsx, .xls, .csv), detects column headers, total row count,
    and returns a sample of rows.
    """
    suffix = file_path.suffix.lower()
    columns: List[str] = []
    total_rows = 0
    sample_rows: List[Dict[str, Any]] = []

    if suffix in (".xlsx", ".xlsm", ".xltx", ".xltm"):
        wb = openpyxl.load_workbook(filename=str(file_path), read_only=True, data_only=True)
        sheet = wb.active
        if sheet is None:
            raise ValueError("Spreadsheet does not contain any active sheet.")

        row_iterator = sheet.iter_rows(values_only=True)
        try:
            header_row = next(row_iterator)
        except StopIteration:
            raise ValueError("Spreadsheet is completely empty.")

        columns = [str(cell).strip() if cell is not None else f"Column_{idx+1}" for idx, cell in enumerate(header_row)]
        # Filter trailing empty column names
        while columns and not columns[-1]:
            columns.pop()

        if not columns:
            raise ValueError("Spreadsheet header row contains no column titles.")

        for row_idx, row in enumerate(row_iterator):
            total_rows += 1
            if len(sample_rows) < max_sample_rows:
                row_dict = {}
                for col_idx, col_name in enumerate(columns):
                    val = row[col_idx] if col_idx < len(row) else None
                    row_dict[col_name] = str(val) if val is not None else ""
                sample_rows.append(row_dict)
        wb.close()

    elif suffix == ".csv":
        # Attempt multiple encodings (utf-8, utf-8-sig, latin-1, cp1252)
        encodings = ["utf-8-sig", "utf-8", "latin-1", "cp1252"]
        content = None
        for enc in encodings:
            try:
                with open(file_path, "r", encoding=enc) as f:
                    content = f.read()
                    break
            except UnicodeDecodeError:
                continue

        if content is None:
            raise ValueError("Could not decode CSV file using standard UTF-8 or Latin-1 encodings.")

        if not content.strip():
            raise ValueError("CSV file is completely empty.")

        # Detect dialect / delimiter (comma, semicolon, tab)
        try:
            dialect = csv.Sniffer().sniff(content[:4096])
            delimiter = dialect.delimiter
        except Exception:
            delimiter = ","

        reader = csv.reader(io.StringIO(content), delimiter=delimiter)
        try:
            header_row = next(reader)
        except StopIteration:
            raise ValueError("CSV file contains no rows.")

        columns = [c.strip() if c.strip() else f"Column_{idx+1}" for idx, c in enumerate(header_row)]
        while columns and not columns[-1]:
            columns.pop()

        if not columns:
            raise ValueError("CSV header row contains no column titles.")

        for row in reader:
            if not row or not any(field.strip() for field in row):
                continue # Skip empty lines
            total_rows += 1
            if len(sample_rows) < max_sample_rows:
                row_dict = {}
                for col_idx, col_name in enumerate(columns):
                    val = row[col_idx] if col_idx < len(row) else ""
                    row_dict[col_name] = val.strip()
                sample_rows.append(row_dict)

    else:
        raise ValueError(f"Unsupported spreadsheet format '{suffix}'. Supported: .xlsx, .csv")

    if total_rows == 0:
        raise ValueError("Spreadsheet has headers but contains zero data rows.")

    return columns, total_rows, sample_rows


def extract_and_validate_all_rows(
    file_path: Path,
    mapping: Dict[str, Optional[str]],
    default_country_code: str = "+91"
) -> List[Dict[str, Any]]:
    """
    Parses all rows from the spreadsheet applying column mapping and validates both email & phone.
    Returns list of parsed records with validation statuses and duplicate flags.
    """
    suffix = file_path.suffix.lower()
    records: List[Dict[str, Any]] = []

    name_col = mapping.get("name_col")
    email_col = mapping.get("email_col")
    phone_col = mapping.get("phone_col")
    salutation_col = mapping.get("salutation_col")
    case_ref_col = mapping.get("case_ref_col")

    seen_emails: Dict[str, int] = {}
    seen_phones: Dict[str, int] = {}

    def clean_cell_str(v: Any) -> str:
        if v is None:
            return ""
        s = str(v).strip()
        return "" if s.lower() == "none" else s

    def process_row_dict(row_dict: Dict[str, Any], row_idx: int):
        raw_name = clean_cell_str(row_dict.get(name_col)) if name_col else ""
        raw_salutation = clean_cell_str(row_dict.get(salutation_col)) if salutation_col else ""
        raw_email = clean_cell_str(row_dict.get(email_col)) if email_col else ""
        raw_phone = clean_cell_str(row_dict.get(phone_col)) if phone_col else ""
        raw_case_ref = clean_cell_str(row_dict.get(case_ref_col)) if case_ref_col else ""

        # Validate Email
        norm_email, email_err = validate_email_address(raw_email) if (email_col and raw_email) else (None, "Empty or invalid email" if email_col else "No email column mapped")
        is_dup_email = False
        if norm_email:
            if norm_email in seen_emails:
                is_dup_email = True
                email_err = f"Duplicate email (also on row {seen_emails[norm_email]}) – allowed only with a separate case document"
            else:
                seen_emails[norm_email] = row_idx

        # Validate Phone
        norm_phone, phone_err = normalize_phone_number(raw_phone, default_country_code) if phone_col else (None, "No phone column mapped")
        is_dup_phone = False
        if norm_phone:
            if norm_phone in seen_phones:
                is_dup_phone = True
                phone_err = f"Duplicate phone number (first seen on row {seen_phones[norm_phone]})"
            else:
                seen_phones[norm_phone] = row_idx

        records.append({
            "row_index": row_idx,
            "raw_name": raw_name,
            "raw_salutation": raw_salutation,
            "raw_email": raw_email,
            "raw_phone": raw_phone,
            "raw_case_ref": raw_case_ref,
            "normalized_email": norm_email,
            "normalized_phone": norm_phone,
            "is_valid_email": (norm_email is not None),
            "email_skip_reason": email_err,
            "is_duplicate_email": is_dup_email,
            "is_valid_phone": (norm_phone is not None and not is_dup_phone),
            "phone_skip_reason": phone_err,
            "is_duplicate_phone": is_dup_phone,
            "raw_data": row_dict
        })

    if suffix in (".xlsx", ".xlsm", ".xltx", ".xltm"):
        wb = openpyxl.load_workbook(filename=str(file_path), read_only=True, data_only=True)
        sheet = wb.active
        if sheet is None:
            raise ValueError("Spreadsheet does not contain any active sheet.")
        row_iterator = sheet.iter_rows(values_only=True)
        header_row = next(row_iterator)
        columns = [str(cell).strip() if cell is not None else f"Column_{idx+1}" for idx, cell in enumerate(header_row)]

        for row_idx, row in enumerate(row_iterator, start=1):
            row_dict = {columns[idx]: (row[idx] if (idx < len(row) and row[idx] is not None) else "") for idx in range(len(columns))}
            process_row_dict(row_dict, row_idx)
        wb.close()

    elif suffix == ".csv":
        encodings = ["utf-8-sig", "utf-8", "latin-1", "cp1252"]
        content = None
        for enc in encodings:
            try:
                with open(file_path, "r", encoding=enc) as f:
                    content = f.read()
                    break
            except UnicodeDecodeError:
                continue

        if content is None:
            raise ValueError("Unable to read CSV content.")

        try:
            dialect = csv.Sniffer().sniff(content[:4096])
            delimiter = dialect.delimiter
        except Exception:
            delimiter = ","

        reader = csv.reader(io.StringIO(content), delimiter=delimiter)
        header_row = next(reader)
        columns = [c.strip() if c.strip() else f"Column_{idx+1}" for idx, c in enumerate(header_row)]

        row_counter = 1
        for row in reader:
            if not row or not any(field.strip() for field in row):
                continue
            row_dict = {columns[idx]: (row[idx] if idx < len(row) else "") for idx in range(len(columns))}
            process_row_dict(row_dict, row_counter)
            row_counter += 1

    return records
