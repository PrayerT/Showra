from django.conf import settings
from django.core import signing

ASR_TICKET_SALT = "showra.capture.realtime-asr.v1"


def issue_realtime_asr_ticket(*, user_id, organization_id, session_id) -> str:
    return signing.dumps(
        {
            "user_id": str(user_id),
            "organization_id": str(organization_id),
            "session_id": str(session_id),
        },
        salt=ASR_TICKET_SALT,
        compress=True,
    )


def decode_realtime_asr_ticket(ticket: str) -> dict[str, str]:
    payload = signing.loads(
        ticket,
        salt=ASR_TICKET_SALT,
        max_age=settings.SHOWRA_ASR_TICKET_TTL_SECONDS,
    )
    return {
        "user_id": str(payload["user_id"]),
        "organization_id": str(payload["organization_id"]),
        "session_id": str(payload["session_id"]),
    }
