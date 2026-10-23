import uuid
import logging
import httpx
from typing import Dict, Any, Optional
from backend.app.config import settings

logger = logging.getLogger("lexflow.messaging.twilio")


class TwilioWhatsAppProvider:
    def __init__(
        self,
        account_sid: Optional[str] = None,
        auth_token: Optional[str] = None,
        from_number: Optional[str] = None
    ):
        self.account_sid = (account_sid or settings.TWILIO_ACCOUNT_SID or "").strip()
        self.auth_token = (auth_token or settings.TWILIO_AUTH_TOKEN or "").strip()
        
        raw_from = (from_number or settings.TWILIO_WHATSAPP_FROM or "+14155238886").strip()
        # Ensure sender is formatted as whatsapp:+...
        if not raw_from.startswith("whatsapp:"):
            self.from_number = f"whatsapp:{raw_from}"
        else:
            self.from_number = raw_from

    def is_configured(self) -> bool:
        """Checks if a valid, non-placeholder Twilio Account SID and Token are present."""
        return bool(
            self.account_sid and 
            self.auth_token and 
            not self.account_sid.startswith("your_") and 
            not self.account_sid.startswith("test_") and 
            len(self.account_sid) > 10
        )

    def send_whatsapp(
        self,
        to_phone: str,
        message_body: str,
        status_callback_url: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Dispatches a WhatsApp message through Twilio REST API.
        Returns a dict: {
            "success": bool,
            "status": "accepted" | "queued" | "failed",
            "message_id": Optional[str],
            "error_message": Optional[str],
            "retryable": bool,
            "is_simulated": bool
        }
        """
        # Ensure recipient number starts with whatsapp:
        clean_to = to_phone.strip()
        if not clean_to.startswith("whatsapp:"):
            clean_to = f"whatsapp:{clean_to}"

        # If credentials are not configured:
        if not self.is_configured():
            logger.warning("Twilio credentials missing or unconfigured. Real WhatsApp dispatch rejected.")
            return {
                "success": False,
                "status": "failed",
                "message_id": None,
                "error_message": "Twilio credentials (TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN) not configured in .env. Real WhatsApp dispatch disabled.",
                "retryable": False,
                "is_simulated": False
            }

        url = f"https://api.twilio.com/2010-04-01/Accounts/{self.account_sid}/Messages.json"
        
        data = {
            "From": self.from_number,
            "To": clean_to,
            "Body": message_body
        }
        if status_callback_url:
            data["StatusCallback"] = status_callback_url

        try:
            with httpx.Client(timeout=15.0) as client:
                response = client.post(
                    url,
                    data=data,
                    auth=(self.account_sid, self.auth_token)
                )

                if response.status_code in (200, 201):
                    res_json = response.json()
                    sid = res_json.get("sid")
                    # Twilio returns 'queued' or 'accepted' initially
                    status = res_json.get("status", "accepted")
                    logger.info(f"Twilio WhatsApp accepted for {to_phone}. SID: {sid}, Status: {status}")
                    return {
                        "success": True,
                        "status": status,
                        "message_id": sid,
                        "error_message": None,
                        "retryable": False,
                        "is_simulated": False
                    }
                elif response.status_code == 429:
                    logger.warning(f"Twilio rate limit exceeded (HTTP 429) for {to_phone}")
                    return {
                        "success": False,
                        "status": "failed",
                        "message_id": None,
                        "error_message": "Twilio concurrency/rate limit exceeded. Retry scheduled.",
                        "retryable": True,
                        "is_simulated": False
                    }
                elif response.status_code in (401, 403):
                    logger.error(f"Twilio authentication failure ({response.status_code})")
                    return {
                        "success": False,
                        "status": "failed",
                        "message_id": None,
                        "error_message": f"Twilio authentication failure ({response.status_code}): Invalid Account SID or Auth Token.",
                        "retryable": False,
                        "is_simulated": False
                    }
                else:
                    err_text = response.text[:250]
                    logger.error(f"Twilio API error ({response.status_code}): {err_text}")
                    return {
                        "success": False,
                        "status": "failed",
                        "message_id": None,
                        "error_message": f"Twilio error ({response.status_code}): {err_text}",
                        "retryable": response.status_code >= 500,
                        "is_simulated": False
                    }

        except httpx.TimeoutException:
            logger.error(f"Timeout connecting to Twilio API for recipient {to_phone}")
            return {
                "success": False,
                "status": "failed",
                "message_id": None,
                "error_message": "Request to Twilio API timed out.",
                "retryable": True,
                "is_simulated": False
            }
        except Exception as ex:
            logger.exception(f"Unexpected error communicating with Twilio: {ex}")
            return {
                "success": False,
                "status": "failed",
                "message_id": None,
                "error_message": f"Network or provider error: {str(ex)}",
                "retryable": True,
                "is_simulated": False
            }
