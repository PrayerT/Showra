from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import Notification
from .notification_providers import deliver_email_notification


@receiver(post_save, sender=Notification)
def send_notification_email(sender, instance, created, **kwargs):
    if created:
        transaction.on_commit(lambda: deliver_email_notification(instance))
