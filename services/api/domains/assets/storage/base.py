from datetime import timedelta
from typing import BinaryIO, Protocol

from pydantic import BaseModel


class UploadPolicy(BaseModel):
    upload_url: str
    storage_key: str
    expires_in_seconds: int
    headers: dict[str, str]


class StoredObject(BaseModel):
    storage_key: str
    size_bytes: int
    mime_type: str
    checksum: str


class StorageAdapter(Protocol):
    """OSS/S3-neutral object storage boundary."""

    async def create_upload_policy(
        self,
        *,
        organization_id: str,
        storage_key: str,
        mime_type: str,
        expires_in: timedelta,
    ) -> UploadPolicy: ...

    async def save_private(
        self, *, storage_key: str, stream: BinaryIO, mime_type: str
    ) -> StoredObject: ...

    async def create_download_url(self, *, storage_key: str, expires_in: timedelta) -> str: ...

    async def exists(self, *, storage_key: str) -> bool: ...
