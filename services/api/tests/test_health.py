import pytest
from django.urls import reverse


@pytest.mark.django_db
def test_health_is_public(client):
    response = client.get(reverse("health"))

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "showra-api"}


def test_cors_preflight_allows_workspace_headers(client, settings):
    origin = "http://192.168.31.32:8080"
    settings.CORS_ALLOWED_ORIGINS = [origin]

    response = client.options(
        reverse("capture-session-list"),
        HTTP_ORIGIN=origin,
        HTTP_ACCESS_CONTROL_REQUEST_METHOD="GET",
        HTTP_ACCESS_CONTROL_REQUEST_HEADERS=(
            "authorization,idempotency-key,x-organization-id"
        ),
    )

    assert response.status_code == 200
    allowed_headers = response.headers["Access-Control-Allow-Headers"].lower()
    assert "idempotency-key" in allowed_headers
    assert "x-organization-id" in allowed_headers
