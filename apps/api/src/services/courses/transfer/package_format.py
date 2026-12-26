"""Private teaching packages. The learner-facing course ZIP is a different format."""
from __future__ import annotations

import hashlib
import io
import json
from zipfile import ZIP_STORED, ZipFile, ZipInfo

FORMAT = "learnhouse-course-package"
SCHEMA_VERSION = 1
MAX_FILE_BYTES = 128 * 1024 * 1024
MAX_TOTAL_BYTES = 512 * 1024 * 1024
MAX_JSON_BYTES = 16 * 1024 * 1024
MAX_FILES = 4096


class PackageError(ValueError):
    """A public reason code and structural location. Never put user data in either."""

    def __init__(self, code: str, location: str = ""):
        self.code = code
        self.location = location
        super().__init__(code, location)


def canonical(value: object) -> bytes:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                          allow_nan=False).encode()
    except (ValueError, TypeError, RecursionError) as exc:
        raise PackageError("invalid_json") from exc


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def record(data: bytes) -> dict:
    return {"bytes": len(data), "sha256": digest(data)}


def build_package(course: dict, assets: dict[str, bytes], *, org_uuid: str, version: str,
                  revision: str, exported_at: str) -> bytes:
    """Use a fixed clock, entry order and no codec-dependent output for retries."""
    data = canonical(course)
    if len(data) > MAX_JSON_BYTES or len(assets) + 2 > MAX_FILES:
        raise PackageError("package_limit")
    payloads = {"course.json": data}
    for key, blob in assets.items():
        if digest(blob) != key or not 0 < len(blob) <= MAX_FILE_BYTES:
            raise PackageError("invalid_asset")
        payloads[f"assets/{key}"] = blob
    files = {path: record(blob) for path, blob in payloads.items()}
    manifest = {
        "format": FORMAT, "schema_version": SCHEMA_VERSION,
        "org_uuid": org_uuid, "course_uuid": course["course_uuid"],
        "version": version, "revision": revision, "exported_at": exported_at,
        "published": course["published"], "public": course["public"],
        "files": files, "content_sha256": digest(canonical(files)),
    }
    payloads["manifest.json"] = canonical(manifest)
    if sum(map(len, payloads.values())) > MAX_TOTAL_BYTES:
        raise PackageError("package_limit")
    stream = io.BytesIO()
    with ZipFile(stream, "w", compression=ZIP_STORED) as archive:
        for path, content in sorted(payloads.items()):
            info = ZipInfo(path, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100600 << 16
            archive.writestr(info, content)
    return stream.getvalue()
