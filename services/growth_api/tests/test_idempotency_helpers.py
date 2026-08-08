import pytest
from rest_framework.exceptions import ParseError
from rest_framework.test import APIRequestFactory

from common.exceptions import GrowthPreconditionFailed
from common.idempotency import (
    canonical_request_hash,
    require_idempotency_key,
    require_if_match_version,
)


def test_canonical_request_hash_is_order_independent():
    first = canonical_request_hash(operation="team.start", payload={"b": 2, "a": 1})
    second = canonical_request_hash(operation="team.start", payload={"a": 1, "b": 2})

    assert first == second


def test_require_idempotency_key_rejects_missing_and_invalid_values():
    factory = APIRequestFactory()

    with pytest.raises(ParseError):
        require_idempotency_key(factory.post("/commands"))
    with pytest.raises(ParseError):
        require_idempotency_key(factory.post("/commands", HTTP_IDEMPOTENCY_KEY="contains spaces"))


def test_require_if_match_version_accepts_etag_and_rejects_missing():
    factory = APIRequestFactory()

    request = factory.patch("/mandates/1", HTTP_IF_MATCH='W/"7"')
    assert require_if_match_version(request) == 7

    with pytest.raises(GrowthPreconditionFailed):
        require_if_match_version(factory.patch("/mandates/1"))
