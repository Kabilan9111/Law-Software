import logging
from sqlalchemy.orm import Session
from backend.app.models import MessageTemplate

logger = logging.getLogger("lexflow.messaging.templates_seed")

DEFAULT_TEMPLATES = [
    {
        "name": "Standard Legal Notice (Email)",
        "channel": "email",
        "subject": "Legal Notification: Matter Update - {{salutation}} {{name}}",
        "body": "Dear {{salutation}} {{name}},\n\nThis is an official communication regarding your active legal matter. Please review the details below or contact our chambers for any clarification.\n\nBest regards,\nGGS Associates",
        "fallback_salutation": "",
        "fallback_name": "Valued Client",
        "is_default": True
    },
    {
        "name": "Court Hearing Reminder (Email)",
        "channel": "email",
        "subject": "Notice: Upcoming Hearing Schedule - {{salutation}} {{name}}",
        "body": "Dear {{salutation}} {{name}},\n\nPlease be advised that the upcoming court hearing for your matter has been listed. Kindly ensure all supplementary filings and records are reviewed prior to the proceeding.\n\nBest regards,\nGGS Associates",
        "fallback_salutation": "",
        "fallback_name": "Valued Client",
        "is_default": False
    },
    {
        "name": "Standard Matter Update (WhatsApp)",
        "channel": "whatsapp",
        "subject": None,
        "body": "Respect {{salutation}} {{name}},\nThis is to inform you regarding the matter we are handling. Kindly contact our office for further details.\nRegards,\nGGS Associates",
        "fallback_salutation": "",
        "fallback_name": "Valued Client",
        "is_default": True
    },
    {
        "name": "Urgent Document Request (WhatsApp)",
        "channel": "whatsapp",
        "subject": None,
        "body": "Dear {{salutation}} {{name}},\nKindly note that our legal team requires urgent verification on your active file. Please message or call our chamber at your earliest convenience.\nRegards,\nGGS Associates",
        "fallback_salutation": "",
        "fallback_name": "Valued Client",
        "is_default": False
    }
]


def seed_default_templates(db: Session):
    """Seeds standard email and WhatsApp templates if the table is empty."""
    try:
        count = db.query(MessageTemplate).count()
        if count == 0:
            logger.info("Seeding initial default email and WhatsApp legal templates...")
            for t_data in DEFAULT_TEMPLATES:
                tmpl = MessageTemplate(**t_data)
                db.add(tmpl)
            db.commit()
            logger.info("Default templates seeded successfully.")
    except Exception as ex:
        db.rollback()
        logger.error(f"Error seeding default templates: {ex}")
