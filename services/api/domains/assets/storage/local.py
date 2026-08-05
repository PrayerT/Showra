import hashlib
from datetime import timedelta
from pathlib import Path
from typing import BinaryIO

from asgiref.sync import sync_to_async
from django.conf import settings
from django.core import signing

from .base import StoredObject, UploadPolicy

UPLOAD_TOKEN_SALT = "showra.local-upload.v1"


def resolve_private_path(storage_key: str) -> Path:
    root = (Path(settings.MEDIA_ROOT) / "private").resolve()
    target = (root / storage_key).resolve()
    if not target.is_relative_to(root):
        raise ValueError("Invalid storage key")
    return target


class LocalStorageAdapter:
    """Development adapter. Production must use OSS or another private object store."""

    async def create_upload_policy(
        self,
        *,
        organization_id: str,
        storage_key: str,
        mime_type: str,
        expires_in: timedelta,
    ) -> UploadPolicy:
        token = signing.dumps(
            {
                "organization_id": organization_id,
                "storage_key": storage_key,
                "mime_type": mime_type,
            },
            salt=UPLOAD_TOKEN_SALT,
            compress=True,
        )
        return UploadPolicy(
            upload_url=f"/api/v1/local-uploads/{token}",
            storage_key=storage_key,
            expires_in_seconds=int(expires_in.total_seconds()),
            headers={"Content-Type": mime_type},
        )

    async def save_private(
        self, *, storage_key: str, stream: BinaryIO, mime_type: str
    ) -> StoredObject:
        return await sync_to_async(_save_private)(storage_key, stream, mime_type)

    async def create_download_url(self, *, storage_key: str, expires_in: timedelta) -> str:
        raise NotImplementedError("Private local downloads use an authenticated API proxy")

    async def exists(self, *, storage_key: str) -> bool:
        return await sync_to_async(resolve_private_path(storage_key).is_file)()


def _save_private(storage_key: str, stream: BinaryIO, mime_type: str) -> StoredObject:
    target = resolve_private_path(storage_key)
    target.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    size = 0
    with target.open("wb") as destination:
        while chunk := stream.read(1024 * 1024):
            size += len(chunk)
            if size > settings.SHOWRA_MAX_UPLOAD_BYTES:
                destination.close()
                target.unlink(missing_ok=True)
                raise ValueError("File exceeds upload limit")
            digest.update(chunk)
            destination.write(chunk)
    return StoredObject(
        storage_key=storage_key,
        size_bytes=size,
        mime_type=mime_type,
        checksum=digest.hexdigest(),
    )


def decode_upload_token(token: str) -> dict[str, str]:
    return signing.loads(token, salt=UPLOAD_TOKEN_SALT, max_age=15 * 60)
