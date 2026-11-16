import html
import re
from typing import Optional, Tuple
from backend.app.config import settings

def clean_paragraph_text(text: str) -> str:
    """Normalizes newlines and escapes HTML while preserving intentional paragraphs."""
    if not text:
        return ""
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    html_paragraphs = []
    for p in paragraphs:
        escaped = html.escape(p).replace("\n", "<br />")
        html_paragraphs.append(f"<p style=\"margin: 0 0 16px 0; line-height: 1.65; color: #334155;\">{escaped}</p>")
    return "".join(html_paragraphs)


def build_legal_transactional_email(
    subject: str,
    body_text: str,
    client_name: Optional[str] = None,
    doc_filename: Optional[str] = None,
    view_url: Optional[str] = None,
    pixel_url: Optional[str] = None,
    firm_name: Optional[str] = None,
    firm_address: Optional[str] = None,
    support_email: Optional[str] = None
) -> Tuple[str, str]:
    """
    Constructs high-deliverability, RFC-compliant multipart transactional emails.
    Features:
    - XHTML 1.0 Transitional markup compatible across Outlook, Gmail, Apple Mail, and Yahoo.
    - Preheader preview text to improve inbox open rates and engagement.
    - Clean text-to-HTML ratio avoiding spam filter heuristic triggers.
    - Non-deceptive tracking pixel (no 'display:none' spam flag).
    - Clear Attorney-Client privilege confidentiality notice and physical office address.
    - Identical high-fidelity plain-text alternative.
    """
    f_name = firm_name or getattr(settings, "LEGAL_FIRM_NAME", "GGS Associates")
    f_addr = firm_address or getattr(settings, "LEGAL_FIRM_ADDRESS", "Chambers of GGS Associates, High Court Complex")
    s_email = support_email or getattr(settings, "BREVO_REPLY_TO_EMAIL", "") or getattr(settings, "BREVO_SENDER_EMAIL", "")
    
    # Extract short plain preview snippet (first 100 chars) for preheader
    preview_snippet = re.sub(r"\s+", " ", body_text or "").strip()[:100]

    # Format HTML Body
    body_html = clean_paragraph_text(body_text)

    # Document attachment / viewer block
    doc_html_block = ""
    doc_plain_block = ""
    if doc_filename and view_url:
        safe_doc_name = html.escape(doc_filename)
        doc_html_block = f"""
        <!-- Document Card -->
        <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="margin: 24px 0 20px 0; background-color: #F8FAFC; border: 1px solid #E2E8F0; border-left: 4px solid #1E3A8A; border-radius: 6px;">
            <tr>
                <td style="padding: 16px 20px;">
                    <div style="font-size: 11px; font-weight: 700; color: #1E3A8A; text-transform: uppercase; letter-spacing: 0.5px; margin-bottom: 6px;">Confidential Legal Document</div>
                    <div style="font-size: 14px; font-weight: 600; color: #0F172A; margin-bottom: 6px;">{safe_doc_name}</div>
                    <div style="font-size: 13px; color: #475569; margin-bottom: 14px; line-height: 1.5;">This case document has been securely issued for your active matter. You may view or download your verified copy below:</div>
                    <table role="presentation" cellpadding="0" cellspacing="0" border="0">
                        <tr>
                            <td align="center" style="border-radius: 4px; background-color: #1E3A8A;">
                                <a href="{view_url}" target="_blank" style="display: inline-block; padding: 10px 18px; font-size: 13px; font-weight: 600; color: #FFFFFF; text-decoration: none; border-radius: 4px; letter-spacing: 0.2px;">
                                    Access Case Document &rarr;
                                </a>
                            </td>
                        </tr>
                    </table>
                    <div style="font-size: 11px; color: #64748B; margin-top: 12px; line-height: 1.4;">
                        Document is also attached as a PDF to this email. Link access is encrypted, authenticated, and access-logged.
                    </div>
                </td>
            </tr>
        </table>
        """
        doc_plain_block = f"""
----------------------------------------------------------------------
CONFIDENTIAL LEGAL DOCUMENT ATTACHED
Document: {doc_filename}
Secure Access Link: {view_url}
(The document is also attached directly as a PDF file to this message)
----------------------------------------------------------------------
"""

    # Tracking Pixel (Deliverability Safe: Avoid 'display:none' which spam engines flag)
    # Only inject if pixel_url is provided and not pointing to localhost in production
    pixel_html = ""
    if pixel_url:
        is_local = "127.0.0.1" in pixel_url or "localhost" in pixel_url
        app_env = getattr(settings, "APP_ENV", "development").lower()
        # In production, do not inject localhost links into real emails
        if not is_local or app_env == "development":
            pixel_html = (
                f'<img src="{pixel_url}" width="1" height="1" alt="" '
                f'style="width: 1px !important; height: 1px !important; border: 0 !important; margin: 0 !important; padding: 0 !important; opacity: 0.01;" />'
            )

    # Full responsive XHTML 1.0 email wrapper
    html_content = f"""<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN" "http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">
<html xmlns="http://www.w3.org/1999/xhtml" lang="en">
<head>
    <meta http-equiv="Content-Type" content="text/html; charset=UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <meta name="format-detection" content="telephone=no" />
    <title>{html.escape(subject)}</title>
</head>
<body style="margin: 0; padding: 0; background-color: #F1F5F9; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; -webkit-font-smoothing: antialiased;">
    <!-- Preheader preview text (Hidden in body, visible in inbox preview) -->
    <div style="display: none; font-size: 1px; color: #F1F5F9; line-height: 1px; max-height: 0px; max-width: 0px; opacity: 0; overflow: hidden; mso-hide: all;">
        {html.escape(preview_snippet)} &zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;&zwnj;&nbsp;
    </div>

    <!-- Outer Wrapper Table -->
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background-color: #F1F5F9; margin: 0; padding: 30px 10px;">
        <tr>
            <td align="center">
                <!-- Main Container (600px Max) -->
                <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="max-width: 600px; background-color: #FFFFFF; border-radius: 8px; border: 1px solid #E2E8F0; box-shadow: 0 1px 3px rgba(0, 0, 0, 0.05); overflow: hidden;">
                    
                    <!-- Header -->
                    <tr>
                        <td style="padding: 24px 32px 20px 32px; background-color: #0F172A; border-bottom: 3px solid #C5A059;">
                            <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">
                                <tr>
                                    <td>
                                        <div style="font-size: 18px; font-weight: 700; color: #FFFFFF; letter-spacing: 0.5px;">{html.escape(f_name)}</div>
                                        <div style="font-size: 11px; color: #94A3B8; margin-top: 3px; letter-spacing: 0.3px; text-transform: uppercase;">Official Legal &amp; Matter Notification</div>
                                    </td>
                                    <td align="right" style="vertical-align: middle;">
                                        <div style="font-size: 10px; color: #C5A059; border: 1px solid #C5A059; padding: 3px 8px; border-radius: 3px; display: inline-block; font-weight: 600; text-transform: uppercase;">LexFlow Verified</div>
                                    </td>
                                </tr>
                            </table>
                        </td>
                    </tr>

                    <!-- Body Content -->
                    <tr>
                        <td style="padding: 32px 32px 24px 32px; font-size: 14px; color: #334155;">
                            {body_html}
                            {doc_html_block}
                        </td>
                    </tr>

                    <!-- Legal Disclaimer & Footer -->
                    <tr>
                        <td style="padding: 20px 32px 28px 32px; background-color: #F8FAFC; border-top: 1px solid #E2E8F0; font-size: 11px; color: #64748B; line-height: 1.5;">
                            <div style="font-weight: 600; color: #475569; margin-bottom: 4px;">{html.escape(f_name)}</div>
                            <div style="margin-bottom: 10px;">{html.escape(f_addr)}</div>
                            
                            <div style="margin-bottom: 8px; padding-top: 8px; border-top: 1px solid #E2E8F0;">
                                <strong>ATTORNEY-CLIENT PRIVILEGED &amp; CONFIDENTIAL:</strong> This electronic message contains information which may be legally privileged and strictly confidential. It is intended solely for the authorized recipient named above. If you are not the intended recipient, any dissemination, copying, distribution or disclosure is strictly prohibited under applicable law.
                            </div>
                            <div>
                                This transactional legal notification was generated via LexFlow Platform. For inquiries regarding this matter, reply directly to this notice or contact our legal registry at {html.escape(s_email or 'our office')}.
                            </div>
                        </td>
                    </tr>

                </table>
                <!-- End Main Container -->
                
                {pixel_html}
            </td>
        </tr>
    </table>
</body>
</html>"""

    # Plain text counterpart
    plain_content = f"""{subject}
======================================================================
{f_name} | Official Legal Notification
======================================================================

{body_text}
{doc_plain_block}

======================================================================
{f_name}
{f_addr}

CONFIDENTIALITY NOTICE:
This electronic transmission contains legally privileged and confidential 
material intended solely for the named recipient. Any unauthorized review, 
use, disclosure, or distribution is strictly prohibited under law. If you are 
not the intended recipient, please notify the sender immediately and delete this message.

Inquiries: Contact {s_email or 'our chambers'}.
======================================================================
"""

    return html_content, plain_content

