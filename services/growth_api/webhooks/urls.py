from django.urls import path

from .views import ChannelEventsWebhookView, ShowraEventsWebhookView

urlpatterns = [
    path(
        "webhooks/showra-events",
        ShowraEventsWebhookView.as_view(),
        name="growth-webhook-showra-events",
    ),
    path(
        "webhooks/channel-events",
        ChannelEventsWebhookView.as_view(),
        name="growth-webhook-channel-events",
    ),
]
