import json
import logging
import os
import re
from base64 import urlsafe_b64encode
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from time import time
from typing import Protocol
from urllib.parse import urlsplit
from uuid import UUID

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

logger = logging.getLogger(__name__)
CACHE_CONTROL = "private, no-store"
EXPIRES_IN = 60
_PREVIEW_CONTEXT = b"learnhouse-outline-preview-v1"
_ENDPOINT = re.compile(r"https://[0-9a-f]{32}\.r2\.cloudflarestorage\.com")
_IMAGE_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".svg": "image/svg+xml",
}
_EXTENSIONLESS_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})


def is_image_identifier(value: str, prefix: str = "") -> bool:
    try:
        return value.startswith(prefix) and str(UUID(value[len(prefix):])) == value[len(prefix):]
    except ValueError:
        return False


@dataclass(frozen=True)
class ImageObject:
    object_key: str
    content_type: str


def without_outline_images(metadata: dict | None) -> dict | None:
    if not isinstance(metadata, dict):
        return None
    outline = metadata.get("outline")
    if not isinstance(outline, dict) or "images" not in outline:
        return metadata
    retained = dict(outline)
    retained.pop("images")
    result = dict(metadata)
    if retained:
        result["outline"] = retained
    else:
        result.pop("outline")
    return result


def get_activity_image(metadata: dict | None, attachment_id: str) -> ImageObject | None:
    outline = metadata.get("outline") if metadata else None
    images = outline.get("images") if isinstance(outline, dict) else None
    entry = images.get(attachment_id) if isinstance(images, dict) else None
    if not isinstance(entry, dict):
        return None

    key = entry.get("objectKey")
    mime = entry.get("contentType")
    if not isinstance(key, str) or not isinstance(mime, str):
        return None
    parts = key.split("/")
    if (len(parts) < 4 or parts[0] != "uploads" or not is_image_identifier(parts[1])
            or parts[2] != attachment_id or len(key.encode()) > 1024
            or "\\" in key or any(ord(c) < 32 or ord(c) == 127 for c in key)
            or any(part in ("", ".", "..") for part in parts)):
        return None
    suffix = Path(key).suffix.lower()
    allowed_mimes = {_IMAGE_TYPES.get(suffix)} if suffix else _EXTENSIONLESS_TYPES
    return ImageObject(key, mime) if mime in allowed_mimes else None


class ObjectSigner(Protocol):
    def get_object(self, *, Bucket: str, Key: str) -> dict: ...
    def generate_presigned_url(self, ClientMethod: str, *, Params: dict[str, str], ExpiresIn: int) -> str: ...


@dataclass(frozen=True)
class ImagePreview:
    origin: str
    cipher: AESGCM

    def url(self, object_key: str, width: int) -> str:
        nonce = os.urandom(12)
        content = json.dumps([object_key, width, int(time()) + EXPIRES_IN]).encode()
        token = nonce + self.cipher.encrypt(nonce, content, _PREVIEW_CONTEXT)
        return f"{self.origin}/preview/{urlsafe_b64encode(token).decode().rstrip('=')}"


@cache
def get_image_preview() -> ImagePreview | None:
    origin = os.environ.get("LEARNHOUSE_OUTLINE_IMAGE_WORKER_ORIGIN", "").rstrip("/")
    key = os.environ.get("LEARNHOUSE_OUTLINE_IMAGE_PREVIEW_KEY", "")
    if not origin and not key:
        return None
    if not re.fullmatch(r"https://[a-z0-9-]+(?:\.[a-z0-9-]+)+", origin) or not re.fullmatch(r"[0-9a-fA-F]{64}", key):
        logger.warning("Outline image transformation disabled: invalid configuration")
        return None
    return ImagePreview(origin, AESGCM(bytes.fromhex(key)))


@dataclass(frozen=True)
class OutlineImages:
    endpoint: str
    bucket: str
    client: ObjectSigner

    def sign(self, image: ImageObject, *, preview_width: int | None = None) -> str:
        if (preview_width is not None and image.content_type in ("image/png", "image/jpeg")
                and Path(image.object_key).suffix.lower() in (".png", ".jpg", ".jpeg")):
            preview = get_image_preview()
            if preview:
                return preview.url(image.object_key, preview_width)
        params = {
            "Bucket": self.bucket, "Key": image.object_key,
            "ResponseCacheControl": CACHE_CONTROL, "ResponseContentType": image.content_type,
        }
        if image.content_type == "image/svg+xml":
            params["ResponseContentDisposition"] = "attachment"
        url = self.client.generate_presigned_url("get_object", Params=params, ExpiresIn=EXPIRES_IN)
        parsed = urlsplit(url)
        if (f"{parsed.scheme}://{parsed.netloc}" != self.endpoint
                or not parsed.path.startswith(f"/{self.bucket}/") or not parsed.query):
            raise ValueError("Unexpected Outline image signing destination")
        return url


@cache
def get_outline_images() -> OutlineImages | None:
    endpoint = os.environ.get("LEARNHOUSE_OUTLINE_R2_ENDPOINT", "")
    bucket = os.environ.get("LEARNHOUSE_OUTLINE_R2_BUCKET", "")
    access_key = os.environ.get("LEARNHOUSE_OUTLINE_R2_ACCESS_KEY_ID", "")
    secret = os.environ.get("LEARNHOUSE_OUTLINE_R2_SECRET_ACCESS_KEY", "")
    if not all((endpoint, bucket, access_key, secret)):
        return None
    try:
        if not _ENDPOINT.fullmatch(endpoint) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", bucket):
            raise ValueError("Invalid Outline R2 endpoint or bucket")
        client = boto3.client(
            "s3", endpoint_url=endpoint, region_name="auto",
            aws_access_key_id=access_key, aws_secret_access_key=secret,
            # IMAGEPIT: Bound remote waits during package materialization.
            config=Config(signature_version="s3v4", s3={"addressing_style": "path"},
                          connect_timeout=3, read_timeout=8, retries={"total_max_attempts": 2}),
        )
        return OutlineImages(endpoint, bucket, client)
    except (ValueError, BotoCoreError, ClientError):
        logger.warning("Outline image delivery disabled: invalid configuration")
        return None


def read_outline_image(metadata: dict | None, attachment_id: str, *, maximum: int) -> bytes:
    """Read an attachment from this activity's trusted map, never from a document URL."""
    if not is_image_identifier(attachment_id) or maximum <= 0:
        raise ValueError("invalid_outline_image")
    image = get_activity_image(metadata, attachment_id)
    store = get_outline_images()
    if image is None or store is None:
        raise ValueError("missing_outline_image")
    response = store.client.get_object(Bucket=store.bucket, Key=image.object_key)
    body = response["Body"]
    try:
        size = response["ContentLength"]
        if not 0 < size <= maximum:
            raise ValueError("invalid_outline_size")
        data = body.read(maximum + 1)
        if len(data) != size:
            raise ValueError("incomplete_outline_image")
        return data
    finally:
        body.close()
