from django.urls import path

from .views import OrganizationContextView, OrganizationListCreateView

urlpatterns = [
    path("organizations", OrganizationListCreateView.as_view(), name="growth-organizations"),
    path("context", OrganizationContextView.as_view(), name="growth-context"),
]
