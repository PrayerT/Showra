import pytest
from django.urls import reverse


def test_liveness_is_public_and_returns_request_id(client):
    response = client.get(reverse("growth-health-live"), HTTP_X_REQUEST_ID="health-check-1")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "service": "showra-growth-api",
        "phase": "slice-2",
    }
    assert response.headers["X-Request-ID"] == "health-check-1"


@pytest.mark.django_db
def test_readiness_checks_database(client):
    response = client.get(reverse("growth-health-ready"))

    assert response.status_code == 200
    assert response.json()["dependencies"] == {"database": "ok"}
