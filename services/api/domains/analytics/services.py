from .models import TrackingEvent

EVENT_SCORES = {
    "page_view": 1,
    "product_view": 3,
    "spec_expand": 4,
    "gallery_open": 2,
    "document_download": 10,
    "three_d_interaction": 6,
    "compare_add": 8,
    "inquiry_cart_add": 15,
    "sample_request_start": 20,
    "return_visit_7d": 12,
    "inquiry_submit": 35,
}


def score_session(session) -> tuple[int, dict]:
    events = TrackingEvent.objects.filter(session=session).values_list("event_type", flat=True)
    event_list = list(events)
    base = sum(EVENT_SCORES.get(event, 0) for event in event_list)
    breadth = min(
        12,
        TrackingEvent.objects.filter(session=session, product__isnull=False)
        .values("product_id")
        .distinct()
        .count()
        * 2,
    )
    identity_bonus = 10 if session.identity_level != "ANONYMOUS_SESSION" else 0
    score = min(100, base + breadth + identity_bonus)
    return score, {
        "event_score": base,
        "product_breadth_bonus": breadth,
        "identity_bonus": identity_bonus,
        "strongest_signals": sorted(
            set(event_list), key=lambda item: EVENT_SCORES.get(item, 0), reverse=True
        )[:5],
    }
