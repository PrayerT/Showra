from django.urls import include, path
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from .views import LivenessView, ReadinessView

urlpatterns = [
    path("health/live", LivenessView.as_view(), name="growth-health-live"),
    path("health/ready", ReadinessView.as_view(), name="growth-health-ready"),
    path("auth/token", TokenObtainPairView.as_view(), name="growth-token"),
    path("auth/refresh", TokenRefreshView.as_view(), name="growth-token-refresh"),
    path("", include("organizations.urls")),
    path("", include("teams.urls")),
    path("", include("team_runtime.urls")),
    path("", include("portfolio.urls")),
    path("", include("journeys.urls")),
    path("", include("webhooks.urls")),
]
