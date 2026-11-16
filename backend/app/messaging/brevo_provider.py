import uuid
import logging
import httpx
from typing import Dict, Any, Optional, List
from backend.app.config import settings

logger = logging.getLogger("lexflow.messaging.brevo")

BREVO_API_URL = "https://api.brevo.com/v3/smtp/email"


class BrevoEmailProvider:
    def __init__(
        self,
        api_key: Optional[str] = None,
        sender_email: Optional[str] = None,
        sender_name: Optional[str] = None,
        reply_to_email: Optional[str] = None,
        reply_to_name: Optional[str] = None
    ):
        if not api_key:
            settings.reload_env()
        self.api_key = (api_key or settings.BREVO_API_KEY or "").strip()
        self.sender_email = (sender_email or settings.BREVO_SENDER_EMAIL or "notifications@lexflow.legal").strip()
        self.sender_name = (sender_name or settings.BREVO_SENDER_NAME or "LexFlow Legal Office").strip()
        self.reply_to_email = (reply_to_email or getattr(settings, "BREVO_REPLY_TO_EMAIL", "") or "").strip()
        self.reply_to_name = (reply_to_name or getattr(settings, "BREVO_REPLY_TO_NAME", "") or self.sender_name).strip()

    def is_configured(self) -> bool:
        """Checks if a valid, non-placeholder Brevo API key is present."""
        return bool(
            self.api_key and 
            not self.api_key.startswith("your_") and 
            not self.api_key.startswith("test_") and 
            len(self.api_key) > 10
        )

    def send_email(
        self,
        to_email: str,
        to_name: str,
        subject: str,
        html_content: str,
        text_content: Optional[str] = None,
        attachments: Optional[List[Dict[str, str]]] = None,
        custom_headers: Optional[Dict[str, str]] = None,
        tags: Optional[List[str]] = None,
        reply_to: Optional[Dict[str, str]] = None
    ) -> Dict[str, Any]:
        """
        Dispatches a transactional email through Brevo API with RFC-compliant deliverability headers.
        Returns a dict: {
            "success": bool,
            "status": "accepted" | "failed",
            "message_id": Optional[str],
            "error_message": Optional[str],
            "retryable": bool,
            "is_simulated": bool
        }
        """
        # If API key is not configured:
        if not self.is_configured():
            logger.warning("Brevo API key is missing or unconfigured. Real email dispatch rejected.")
            return {
                "success": False,
                "status": "failed",
                "message_id": None,
                "error_message": "Brevo API key is not configured in .env (BREVO_API_KEY missing). Real email dispatch disabled.",
                "retryable": False,
                "is_simulated": False
            }

        headers = {
            "api-key": self.api_key,
            "accept": "application/json",
            "content-type": "application/json"
        }

        # RFC Compliance and Deliverability Headers
        email_headers = {
            "X-Mailer": "LexFlow Legal Management Platform",
            "Auto-Submitted": "auto-generated",
            "X-Auto-Response-Suppress": "OOF, AutoReply"
        }
        if custom_headers:
            email_headers.update(custom_headers)

        payload: Dict[str, Any] = {
            "sender": {
                "name": self.sender_name,
                "email": self.sender_email
            },
            "to": [
                {
                    "email": to_email,
                    "name": to_name
                }
            ],
            "subject": subject,
            "htmlContent": html_content,
            "headers": email_headers,
            "tags": tags or ["lexflow-legal-notice"]
        }

        # Handle Reply-To
        effective_reply_to = reply_to
        if not effective_reply_to and self.reply_to_email:
            effective_reply_to = {
                "email": self.reply_to_email,
                "name": self.reply_to_name
            }
        if effective_reply_to and effective_reply_to.get("email"):
            payload["replyTo"] = effective_reply_to

        if text_content:
            payload["textContent"] = text_content
        if attachments:
            payload["attachment"] = [
                {
                    "name": att["name"],
                    "content": att["content"]
                }
                for att in attachments
                if "content" in att and "name" in att
            ]

        try:
            with httpx.Client(timeout=15.0) as client:
                response = client.post(BREVO_API_URL, json=payload, headers=headers)
                
                if response.status_code in (200, 201):
                    data = response.json()
                    message_id = data.get("messageId")
                    logger.info(f"Brevo email accepted for {to_email}. MessageId: {message_id}")
                    return {
                        "success": True,
                        "status": "accepted",
                        "message_id": message_id,
                        "error_message": None,
                        "retryable": False,
                        "is_simulated": False
                    }
                elif response.status_code == 429:
                    # Rate limit exceeded
                    logger.warning(f"Brevo rate limit exceeded (HTTP 429) for {to_email}: {response.text}")
                    return {
                        "success": False,
                        "status": "failed",
                        "message_id": None,
                        "error_message": "Brevo rate limit exceeded (HTTP 429). Retry scheduled.",
                        "retryable": True,
                        "is_simulated": False
                    }
                elif response.status_code in (401, 403):
                    # Authentication / Permission issue
                    brevo_detail = response.text.strip()
                    logger.error(f"Brevo auth failure ({response.status_code}): {brevo_detail}")
                    return {
                        "success": False,
                        "status": "failed",
                        "message_id": None,
                        "error_message": f"Brevo authentication failure ({response.status_code}): {brevo_detail or 'Invalid or unapproved API key.'}",
                        "retryable": False,
                        "is_simulated": False
                    }
                else:
                    error_msg = f"Brevo API error ({response.status_code}): {response.text[:200]}"
                    logger.error(error_msg)
                    return {
                        "success": False,
                        "status": "failed",
                        "message_id": None,
                        "error_message": error_msg,
                        "retryable": response.status_code >= 500,
                        "is_simulated": False
                    }

        except httpx.TimeoutException:
            logger.error(f"Timeout connecting to Brevo API for recipient {to_email}")
            return {
                "success": False,
                "status": "failed",
                "message_id": None,
                "error_message": "Request to Brevo API timed out.",
                "retryable": True,
                "is_simulated": False
            }
        except Exception as ex:
            logger.exception(f"Unexpected error communicating with Brevo: {ex}")
            return {
                "success": False,
                "status": "failed",
                "message_id": None,
                "error_message": f"Network or provider error: {str(ex)}",
                "retryable": True,
                "is_simulated": False
            }
