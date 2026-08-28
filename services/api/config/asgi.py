import os
from importlib import import_module

from channels.auth import AuthMiddlewareStack
from channels.routing import ProtocolTypeRouter, URLRouter
from channels.security.websocket import OriginValidator
from django.conf import settings
from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

django_asgi_application = get_asgi_application()
websocket_urlpatterns = import_module("domains.capture.routing").websocket_urlpatterns


class BrowserOriginValidator:
    """Validate browser origins while preserving native clients without Origin."""

    def __init__(self, application):
        self.application = application
        self.browser_validator = OriginValidator(application, settings.CORS_ALLOWED_ORIGINS)

    async def __call__(self, scope, receive, send):
        has_origin = any(name.lower() == b"origin" for name, _ in scope.get("headers", []))
        target = self.browser_validator if has_origin else self.application
        return await target(scope, receive, send)


application = ProtocolTypeRouter(
    {
        "http": django_asgi_application,
        "websocket": BrowserOriginValidator(AuthMiddlewareStack(URLRouter(websocket_urlpatterns))),
    }
)
