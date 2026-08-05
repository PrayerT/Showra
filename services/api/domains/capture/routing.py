from django.urls import path

from .consumers import RealtimeASRConsumer

websocket_urlpatterns = [
    path("ws/v1/capture-sessions/<uuid:session_id>/asr", RealtimeASRConsumer.as_asgi()),
]
