import re
import html
from typing import Dict, Any, Tuple, Optional

# List of common prefixes/honorifics in legal and professional correspondence
KNOWN_HONORIFICS = [
    "mr.", "mr", "mrs.", "mrs", "ms.", "ms", "miss",
    "dr.", "dr", "adv.", "adv", "advocate", "prof.", "prof",
    "shri", "smt.", "smt", "shrimati", "kumari", "km.", "km",
    "hon.", "hon", "hon'ble", "justice", "sir", "madam"
]


def normalize_whitespace(text: Optional[str]) -> str:
    """Collapses repeated whitespace and tabs into a single space and strips boundaries."""
    if not text:
        return ""
    return re.sub(r"\s+", " ", str(text)).strip()


def sanitize_header_injection(text: Optional[str]) -> str:
    """Prevents CRLF email header injection by replacing newlines with spaces."""
    if not text:
        return ""
    clean = str(text).replace("\r", " ").replace("\n", " ")
    return normalize_whitespace(clean)


def extract_salutation_and_clean_name(
    raw_name: Optional[str],
    raw_salutation: Optional[str],
    fallback_salutation: str = "",
    fallback_name: str = "Valued Client"
) -> Tuple[str, str]:
    """
    Cleans and harmonizes salutation and client name:
    1. Normalizes whitespace and supports multi-word Unicode names.
    2. Strictly prevents redundant duplicate salutations (e.g. 'Mr. Mr. Ganesh').
       If the raw name already starts with an honorific/title (e.g. 'Dr. APJ Abdul Kalam' or 'Mr. Ganesh'),
       that title is extracted or stripped so {{salutation}} {{name}} produces exactly one salutation.
    3. Respects fallback values when title or name is missing.
    """
    clean_name = normalize_whitespace(raw_name)
    clean_salutation = normalize_whitespace(raw_salutation)

    if not clean_name:
        clean_name = fallback_name

    # Check if clean_name starts with any known honorific
    name_parts = clean_name.split(" ")
    first_word_lower = name_parts[0].lower().rstrip(".")
    first_word_raw = name_parts[0]

    found_in_name = False
    for honorific in KNOWN_HONORIFICS:
        if first_word_lower == honorific.rstrip("."):
            found_in_name = True
            break

    if found_in_name and len(name_parts) > 1:
        # The name itself already includes a title (e.g. "Mr. John", "Dr. Sharma")
        if not clean_salutation:
            # If salutation was not explicitly passed in its own column, adopt it from the name
            clean_salutation = first_word_raw
            clean_name = " ".join(name_parts[1:])
        else:
            # Both were provided! Strip the title from the name to prevent "Mr. Mr. John"
            clean_name = " ".join(name_parts[1:])
    elif not clean_salutation:
        clean_salutation = fallback_salutation

    # If salutation has no trailing dot but is a standard abbreviation, add or keep clean
    clean_salutation = normalize_whitespace(clean_salutation)
    clean_name = normalize_whitespace(clean_name)

    return clean_salutation, clean_name


def render_template_string(
    template_text: str,
    context: Dict[str, Any],
    escape_html: bool = False
) -> str:
    """
    Replaces template placeholders like {{name}}, {{salutation}}, {{email}}, {{phone}}
    with context values. If escape_html is True, personalized values are safely HTML-escaped.
    """
    if not template_text:
        return ""

    result = template_text

    # Match {{ variable }} with optional whitespace inside braces
    placeholder_pattern = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")

    def replace_match(match):
        var_name = match.group(1).lower()
        val = context.get(var_name, "")
        val_str = str(val) if val is not None else ""
        if escape_html:
            return html.escape(val_str)
        return val_str

    return placeholder_pattern.sub(replace_match, result)


def personalize_message(
    template_subject: Optional[str],
    template_body: str,
    recipient_data: Dict[str, Any],
    fallback_salutation: str = "",
    fallback_name: str = "Valued Client",
    is_html: bool = False
) -> Dict[str, Any]:
    """
    Renders fully personalized subject, plain text body, and HTML body for a recipient.
    """
    raw_name = recipient_data.get("raw_name") or recipient_data.get("name")
    raw_salutation = recipient_data.get("raw_salutation") or recipient_data.get("salutation")
    email = recipient_data.get("normalized_email") or recipient_data.get("email") or ""
    phone = recipient_data.get("normalized_phone") or recipient_data.get("phone") or ""

    salutation, name = extract_salutation_and_clean_name(
        raw_name=raw_name,
        raw_salutation=raw_salutation,
        fallback_salutation=fallback_salutation,
        fallback_name=fallback_name
    )

    context = {
        "name": name,
        "salutation": salutation,
        "email": email,
        "phone": phone
    }

    # Also include any raw spreadsheet custom columns (lowercased keys)
    raw_data = recipient_data.get("raw_data") or {}
    for k, v in raw_data.items():
        clean_k = str(k).lower().strip().replace(" ", "_")
        if clean_k not in context:
            context[clean_k] = str(v) if v is not None else ""

    # Subject personalization (always plain text, sanitized against CRLF injection)
    rendered_subject = None
    if template_subject:
        raw_rendered_subj = render_template_string(template_subject, context, escape_html=False)
        rendered_subject = sanitize_header_injection(raw_rendered_subj)

    # Plain-text body (for WhatsApp and email text alternative)
    plain_body = render_template_string(template_body, context, escape_html=False)

    # Clean double spaces that might occur if salutation was empty: e.g. "Respect  Kumar" -> "Respect Kumar"
    plain_body = re.sub(r"[ ]{2,}", " ", plain_body)

    # HTML body (for HTML emails)
    # 1. Escape personalized values safely
    html_safe_body = render_template_string(template_body, context, escape_html=True)
    html_safe_body = re.sub(r"[ ]{2,}", " ", html_safe_body)
    
    # If the template body is plain text (no HTML tags), convert newlines to <br> for HTML rendering
    if "<p>" not in html_safe_body.lower() and "<div>" not in html_safe_body.lower():
        html_rendered = "<p style='font-family: Arial, sans-serif; font-size: 14px; line-height: 1.6; color: #1E293B;'>" + \
                        html_safe_body.replace("\n\n", "</p><p style='font-family: Arial, sans-serif; font-size: 14px; line-height: 1.6; color: #1E293B;'>").replace("\n", "<br>") + \
                        "</p>"
    else:
        html_rendered = html_safe_body

    return {
        "salutation": salutation,
        "name": name,
        "personalized_subject": rendered_subject,
        "plain_body": plain_body,
        "html_body": html_rendered
    }
