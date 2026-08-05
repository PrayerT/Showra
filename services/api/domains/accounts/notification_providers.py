import logging
from typing import Protocol

from django.conf import settings
from django.core.mail import send_mail

logger = logging.getLogger(__name__)


class NotificationProvider(Protocol):
    def send(self, *, recipients: list[str], subject: str, message: str) -> None: ...


class DjangoEmailNotificationProvider:
    def send(self, *, recipients: list[str], subject: str, message: str) -> None:
        if not recipients:
            return
        send_mail(
            subject,
            message,
            settings.DEFAULT_FROM_EMAIL,
            recipients,
            fail_silently=False,
        )


def deliver_email_notification(notification) -> None:
    preference_key = {
        "NEW_INQUIRY": "new_inquiry",
        "HIGH_INTENT": "high_intent",
        "CAPTURE_INPUT_REQUIRED": "job_failure",
        "PRODUCT_REVIEW_READY": "review_ready",
        "PROCESSING_FAILED": "job_failure",
    }.get(notification.type, notification.type.lower())
    if notification.organization.notification_preferences.get(preference_key, True) is False:
        return
    if notification.user_id:
        recipients = [notification.user.email] if notification.user.email else []
    else:
        recipients = list(
            notification.organization.organizationmember_set.filter(
                is_active=True,
                role__in=["OWNER", "ADMIN", "SALES"],
                user__email__gt="",
            ).values_list("user__email", flat=True)
        )
    try:
        DjangoEmailNotificationProvider().send(
            recipients=recipients,
            subject=f"[Showra] {notification.title}",
            message=f"{notification.message}\n\n{notification.action_url}",
        )
    except Exception:
        logger.exception("Failed to deliver notification %s", notification.id)
