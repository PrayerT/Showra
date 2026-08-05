import base64
import hashlib
import hmac
import json
import secrets
import uuid

from django.conf import settings

from .models import IntegrationSecret


class SecretStoreError(RuntimeError):
    pass


class LocalProtectedSecretStore:
    """Replaceable DB-backed test/local store with authenticated encryption-like protection."""

    @staticmethod
    def _key():
        return hashlib.sha256(f"showra-integration:{settings.SECRET_KEY}".encode()).digest()

    @classmethod
    def _keystream(cls, nonce, length):
        blocks = []
        counter = 0
        while sum(len(block) for block in blocks) < length:
            blocks.append(
                hmac.new(
                    cls._key(),
                    nonce + counter.to_bytes(4, "big"),
                    hashlib.sha256,
                ).digest()
            )
            counter += 1
        return b"".join(blocks)[:length]

    @classmethod
    def _protect(cls, payload):
        plaintext = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        nonce = secrets.token_bytes(16)
        stream = cls._keystream(nonce, len(plaintext))
        ciphertext = bytes(left ^ right for left, right in zip(plaintext, stream, strict=True))
        signature = hmac.new(cls._key(), nonce + ciphertext, hashlib.sha256).digest()
        encoded = base64.urlsafe_b64encode(nonce + ciphertext + signature).decode()
        return f"v1.{encoded}"

    @classmethod
    def _unprotect(cls, protected):
        try:
            version, encoded = protected.split(".", 1)
            if version != "v1":
                raise ValueError
            raw = base64.urlsafe_b64decode(encoded.encode())
            nonce, ciphertext, signature = raw[:16], raw[16:-32], raw[-32:]
            expected = hmac.new(cls._key(), nonce + ciphertext, hashlib.sha256).digest()
            if not hmac.compare_digest(signature, expected):
                raise ValueError
            stream = cls._keystream(nonce, len(ciphertext))
            plaintext = bytes(
                left ^ right for left, right in zip(ciphertext, stream, strict=True)
            )
            return json.loads(plaintext)
        except (ValueError, TypeError, json.JSONDecodeError) as error:
            raise SecretStoreError("Stored integration secret is invalid") from error

    def put(self, *, organization, payload, ref=None):
        secret_ref = ref or f"local://integration/{uuid.uuid4()}"
        IntegrationSecret.objects.update_or_create(
            organization=organization,
            ref=secret_ref,
            defaults={"protected_payload": self._protect(payload)},
        )
        return secret_ref

    def get(self, *, organization, ref):
        try:
            item = IntegrationSecret.objects.get(organization=organization, ref=ref)
        except IntegrationSecret.DoesNotExist as error:
            raise SecretStoreError("Integration secret reference does not exist") from error
        return self._unprotect(item.protected_payload)


def get_secret_store():
    return LocalProtectedSecretStore()
