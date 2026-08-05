import hashlib
import json

from .base import ChannelProviderError


class MockChannelProvider:
    """Deterministic channel adapter with explicit, fixture-driven failure modes."""

    key = "mock_channel"

    def _behavior(self, config: dict, content: dict | None = None) -> dict:
        behavior = dict(config.get("mock_behavior") or {})
        if config.get("force_failure"):
            behavior["failure"] = True
        if config.get("force_rate_limit"):
            behavior["rate_limit"] = True
        if config.get("review_pending"):
            behavior["review_pending"] = True
        if content:
            behavior.update(content.get("_mock") or {})
        return behavior

    def _authorize(self, config: dict, credentials: dict) -> None:
        if config.get("require_token") and not credentials.get("token"):
            raise ChannelProviderError("Invalid channel credentials", code="AUTH_FAILED")

    def _simulate(
        self,
        config: dict,
        content: dict | None = None,
        *,
        operation: str = "validate",
    ) -> dict:
        behavior = self._behavior(config, content)
        rate_limit_operations = set(behavior.get("rate_limit_operations") or [])
        if behavior.get("rate_limit") or operation in rate_limit_operations:
            raise ChannelProviderError(
                "Mock channel rate limit exceeded",
                code="RATE_LIMITED",
                retryable=True,
                status_code=429,
            )
        failure_operations = set(behavior.get("failure_operations") or [])
        if behavior.get("failure") or operation in failure_operations:
            raise ChannelProviderError(
                str(behavior.get("failure_message") or "Mock channel operation failed"),
                code=str(behavior.get("failure_code") or "MOCK_FAILURE"),
            )

        rejected = set(config.get("reject_fields") or [])
        rejected.update(behavior.get("reject_fields") or [])
        field_errors = {}
        for field in sorted(rejected):
            if content is None:
                continue
            if field in content:
                field_errors[field] = "Field rejected by mock channel"
            for item in content.get("products", []):
                if field in item:
                    field_errors[f"products.{item.get('product_id')}.{field}"] = (
                        "Field rejected by mock channel"
                    )
        if field_errors:
            raise ChannelProviderError(
                "One or more fields were rejected",
                code="FIELD_REJECTED",
                field_errors=field_errors,
            )
        return behavior

    @staticmethod
    def _content_hash(content: dict) -> str:
        canonical = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        return hashlib.sha256(canonical.encode()).hexdigest()

    @staticmethod
    def _external_id(idempotency_key: str) -> str:
        digest = hashlib.sha256(idempotency_key.encode()).hexdigest()[:24]
        return f"mock_{digest}"

    def health(self, *, config: dict, credentials: dict) -> dict:
        self._authorize(config, credentials)
        self._simulate(config)
        return {"healthy": True, "provider": self.key}

    def validate(self, *, config: dict, credentials: dict, content: dict) -> dict:
        self._authorize(config, credentials)
        behavior = self._simulate(config, content)
        return {
            "valid": True,
            "review_pending": bool(behavior.get("review_pending")),
            "content_hash": self._content_hash(content),
        }

    def publish(
        self,
        *,
        config: dict,
        credentials: dict,
        content: dict,
        idempotency_key: str,
    ) -> dict:
        validation = self.validate(config=config, credentials=credentials, content=content)
        self._simulate(config, content, operation="publish")
        return {
            "external_id": self._external_id(idempotency_key),
            "status": "REVIEW_PENDING" if validation["review_pending"] else "PUBLISHED",
            "content_hash": validation["content_hash"],
        }

    def update(
        self,
        *,
        config: dict,
        credentials: dict,
        external_id: str,
        content: dict,
        idempotency_key: str,
    ) -> dict:
        del idempotency_key
        validation = self.validate(config=config, credentials=credentials, content=content)
        self._simulate(config, content, operation="update")
        return {
            "external_id": external_id,
            "status": "REVIEW_PENDING" if validation["review_pending"] else "PUBLISHED",
            "content_hash": validation["content_hash"],
        }

    def unpublish(
        self,
        *,
        config: dict,
        credentials: dict,
        external_id: str,
        idempotency_key: str,
    ) -> dict:
        del idempotency_key
        self._authorize(config, credentials)
        self._simulate(config, operation="unpublish")
        return {"external_id": external_id, "status": "UNPUBLISHED"}
