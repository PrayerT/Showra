from common.request_ids import REQUEST_ID_MAX_LENGTH, bounded_request_id


def test_bounded_request_id_is_stable_readable_and_middleware_compatible() -> None:
    short = bounded_request_id("slice3:campaign:account")
    long_value = "slice3:" + "campaign:" * 10 + "account"
    first = bounded_request_id(long_value)

    assert short == "slice3-campaign-account"
    assert first == bounded_request_id(long_value)
    assert len(first) == REQUEST_ID_MAX_LENGTH
    assert all(character.isalnum() or character in "._-" for character in first)
    assert first != bounded_request_id(long_value + "-changed")
