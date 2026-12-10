import re
from contextlib import closing
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import UUID


OUTLINE_HOST = "outline.itpit.net"
BUCKET = "outline-originals"
R2_ENDPOINT = re.compile(r"https://[0-9a-f]{32}\.r2\.cloudflarestorage\.com")
MIMES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".svg": "image/svg+xml",
}
RASTER_MIMES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})


class ImageImportError(ValueError):
    pass


def uuid_value(value, prefix=""):
    if not isinstance(value, str) or not value.startswith(prefix):
        raise ImageImportError("Invalid identifier")
    suffix = value.removeprefix(prefix)
    try:
        valid = str(UUID(suffix)) == suffix
    except ValueError:
        valid = False
    if not valid:
        raise ImageImportError("Invalid identifier")
    return value


def outline_attachment_id(src):
    if not isinstance(src, str):
        return None
    parts = urlsplit(src)
    if (parts.scheme, parts.netloc) not in {("", ""), ("https", OUTLINE_HOST)}:
        return None
    if parts.path != "/api/attachments.redirect" or parts.fragment:
        return None
    query = parse_qs(parts.query, strict_parsing=True)
    if set(query) != {"id"} or len(query["id"]) != 1:
        raise ImageImportError("Invalid Outline attachment URL")
    return uuid_value(query["id"][0])


def image_entry(attachment_id, key, mime):
    if not isinstance(key, str):
        raise ImageImportError("Invalid R2 image key")
    parts = key.split("/")
    if (len(parts) < 4 or parts[0] != "uploads" or parts[2] != attachment_id
            or len(key.encode()) > 1024 or "\\" in key
            or any(ord(char) < 32 or ord(char) == 127 for char in key)
            or any(part in ("", ".", "..") for part in parts)):
        raise ImageImportError("Invalid R2 image key")
    uuid_value(parts[1])
    suffix = Path(key).suffix.lower()
    allowed_mimes = {MIMES.get(suffix)} if suffix else RASTER_MIMES
    if not isinstance(mime, str) or mime not in allowed_mimes:
        raise ImageImportError("Outline attachment MIME type differs from its image format")
    return {"objectKey": key, "contentType": mime}


def raster_signature_mime(header):
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if header.startswith(b"RIFF") and header[8:16] in (b"WEBPVP8 ", b"WEBPVP8L", b"WEBPVP8X"):
        return "image/webp"
    return None


def object_metadata(attachment, endpoint, s3):
    parts = urlsplit(attachment["signedUrl"])
    prefix = f"/{BUCKET}/"
    if (f"{parts.scheme}://{parts.netloc}" != endpoint
            or not parts.path.startswith(prefix) or not parts.query.startswith("X-Amz-")
            or parts.fragment):
        raise ImageImportError("Attachment points outside the fixed R2 bucket")
    key = unquote(parts.path.removeprefix(prefix), errors="strict")
    mime = attachment["contentType"]
    entry = image_entry(uuid_value(attachment["id"]), key, mime)
    actual = s3.head_object(Bucket=BUCKET, Key=key)
    if actual["ContentLength"] != attachment["size"] or actual["ContentType"] != mime:
        raise ImageImportError("R2 image size or MIME type differs from Outline")
    if not Path(key).suffix:
        if not actual.get("ETag"):
            raise ImageImportError("Extensionless R2 image is missing its ETag")
        response = s3.get_object(Bucket=BUCKET, Key=key, Range="bytes=0-15", IfMatch=actual["ETag"])
        with closing(response["Body"]) as body:
            if raster_signature_mime(body.read(16)) != mime:
                raise ImageImportError("R2 image signature differs from its MIME type")
    return entry
