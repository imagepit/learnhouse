"""Transfer LearnHouse course archives through the private exchange volume."""
import argparse
from collections import Counter
from contextlib import contextmanager, suppress
from datetime import datetime
import errno
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import struct
import sys
import tempfile
import time
import unicodedata
from zipfile import BadZipFile, ZIP_STORED, ZipFile

MAX_BYTES = 537919488
MAX_CONTENT_BYTES = 512 * 1024 ** 2
MAX_JSON_BYTES = 16 * 1024 ** 2
MAX_REQUEST_BYTES = MAX_JSON_BYTES + 8192
MAX_ENTRY_BYTES = 128 * 1024 ** 2
MAX_ENTRIES = 4096
MANIFEST_KEYS = {
    "format", "schema_version", "org_uuid", "course_uuid", "version", "revision",
    "exported_at", "published", "public", "files", "content_sha256",
}
UUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}")
COURSE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,102}")
ALIAS = re.compile(r"[A-Za-z0-9_-]{1,80}")
SHA256 = re.compile(r"[a-f0-9]{64}")
ASSET = re.compile(r"assets/[a-f0-9]{64}")
YEAR = re.compile(r"(?:19[0-9]{2}|[2-9][0-9]{3})年度")
CLASSIFICATIONS = {"annual": "通年研修", "newhire": "新人研修"}
RECEIPT_FIELDS = ("schema", "operation_id", "lease", "org_uuid", "version", "kind", "size", "sha256")
REQUEST_FIELDS = set(RECEIPT_FIELDS) | {
    "lease_until", "course_uuid", "course_name", "category", "year", "destination", "drive_file_id",
}
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
ZIP_END = struct.Struct("<4s4H2LH")
BLOCK = 65536


class Refused(Exception):
    """An error safe to return in a receipt."""


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def unique_keys(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate_json_key")
    return result


def canonical(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def load_destinations(path, transport):
    with path.open("rb") as handle:
        raw = handle.read(256 * 1024 + 1)
    if len(raw) > 256 * 1024:
        raise ValueError("invalid_destinations")
    data = json.loads(raw, object_pairs_hook=unique_keys)
    if not isinstance(data, dict) or not data:
        raise ValueError("invalid_destinations")
    destinations = {}
    registered = set()
    for org, item in data.items():
        if (not matches(IDENTIFIER, org) or not isinstance(item, dict)
                or item.keys() != {"destination", "root_id", "root_parent_id", "owner_email"}
                or not matches(ALIAS, item["destination"])
                or not all(matches(IDENTIFIER, item[key]) for key in ("root_id", "root_parent_id"))
                or not isinstance(item["owner_email"], str)
                or not re.fullmatch(r"[^@\s]+@[^@\s]+", item["owner_email"])):
            raise ValueError("invalid_destinations")
        ids = {item["root_id"], item["root_parent_id"]}
        if len(ids) != 2 or ids & registered:
            raise ValueError("invalid_destinations")
        registered.update(ids)
        destinations[org] = (item["destination"], transport.CourseArchiveScope(
            org, item["root_id"], item["root_parent_id"], item["owner_email"]))
    return destinations


@contextmanager
def directory(path, *, parent=None):
    """Pin directory entries without following links, including ancestors of the root."""
    if parent is not None:
        fd = os.open(path, DIRECTORY_FLAGS, dir_fd=parent)
    else:
        path = Path(path)
        if not path.is_absolute() or ".." in path.parts or len(path.parts) < 2:
            raise Refused("scope_mismatch")
        fd = os.open("/", DIRECTORY_FLAGS)
    try:
        if parent is None:
            for part in path.parts[1:]:
                child = os.open(part, DIRECTORY_FLAGS, dir_fd=fd)
                os.close(fd)
                fd = child
        yield fd
    finally:
        os.close(fd)


@contextmanager
def regular_file(fd, name, maximum):
    with os.fdopen(os.open(name, READ_FLAGS, dir_fd=fd), "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > maximum:
            raise Refused("archive_mismatch" if name == "upload.zip" else "scope_mismatch")
        yield handle


def regular_exists(fd, name):
    try:
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise Refused("scope_mismatch")
    return True


@contextmanager
def atomic_output(fd, name, *, deadline=None):
    temporary = "." + name + ".drive-tmp"
    with suppress(FileNotFoundError):
        os.unlink(temporary, dir_fd=fd)
    try:
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                               0o600, dir_fd=fd), "wb") as output:
            yield output
            output.flush()
            os.fsync(output.fileno())
        regular_exists(fd, name)
        if deadline is not None:
            check_deadline(deadline)
        os.replace(temporary, name, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=fd)


def load_request(fd, operation_id, lease):
    with regular_file(fd, "request.json", MAX_REQUEST_BYTES) as handle:
        data = handle.read(MAX_REQUEST_BYTES + 1)
    if len(data) > MAX_REQUEST_BYTES:
        raise Refused("scope_mismatch")
    request = json.loads(data, object_pairs_hook=unique_keys)
    if (not isinstance(request, dict) or request.keys() != REQUEST_FIELDS
            or type(request["schema"]) is not int or request["schema"] != 1
            or request["operation_id"] != operation_id or request["lease"] != lease
            or not matches(IDENTIFIER, request["org_uuid"]) or not matches(UUID, request["version"])
            or request["kind"] not in ("save", "check", "restore")
            or type(request["size"]) is not int or not matches(SHA256, request["sha256"])):
        raise Refused("scope_mismatch")
    return request


def check_deadline(deadline):
    if time.monotonic() >= deadline:
        raise Refused("transfer_timeout")


def request_deadline(request):
    expiry = request["lease_until"]
    if type(expiry) not in (float, int) or not 0 < expiry < 1e12:
        raise Refused("scope_mismatch")
    remaining = expiry - time.time()
    if remaining <= 0:
        raise Refused("transfer_timeout")
    if remaining > 900:
        raise Refused("scope_mismatch")
    return time.monotonic() + remaining


def folder_names(course_uuid, course_name, category, year):
    title = unicodedata.normalize("NFC", course_name)
    title = "".join(c if c in " _-" or unicodedata.category(c)[0] in "LMN" else "-"
                    for c in title).strip(" _-")
    course = f"{course_uuid}-{title or 'course'}"[:128].rstrip()
    if category == "annual":
        return CLASSIFICATIONS[category], course
    return CLASSIFICATIONS[category], f"{year}年度", course


def scoped_folder(client, names, *, create=False):
    parents = ()
    for name in names:
        if create:
            folder_id = client.ensure_folder(parents, name)
        else:
            folder = next((item for item in client.list_entries(parents) if item["name"] == name), None)
            if folder is None:
                raise Refused("missing_file")
            if folder["kind"] != "folder":
                raise Refused("scope_mismatch")
            folder_id = folder["id"]
        parents += ((name, folder_id),)
    return parents


def stream_record(source, maximum, deadline, sink=None):
    sha = hashlib.sha256()
    size = 0
    while block := source.read(BLOCK):
        check_deadline(deadline)
        size += len(block)
        if size > maximum:
            raise Refused("archive_mismatch")
        sha.update(block)
        if sink is not None:
            sink.write(block)
    return {"bytes": size, "sha256": sha.hexdigest()}


class BoundedSink:
    def __init__(self, output, size, deadline):
        self.output, self.remaining, self.deadline = output, size, deadline

    def write(self, block):
        check_deadline(self.deadline)
        self.remaining -= len(block)
        if self.remaining < 0:
            raise Refused("archive_mismatch")
        self.output.write(block)


def readback_id(record, size, sha256, file_id=None):
    if (not matches(IDENTIFIER, record.get("id")) or record.get("bytes") != size
            or record.get("sha256") != sha256 or (file_id is not None and record["id"] != file_id)):
        raise Refused("archive_mismatch")
    return record["id"]


def read_archive(client, parents, version, target, size, sha256, file_id, deadline):
    with target.open("xb") as output:
        record = client.read_version(parents, version, size=size, sha256=sha256, file_id=file_id,
                                     sink=BoundedSink(output, size, deadline))
    return readback_id(record, size, sha256, file_id)


def archive_metadata(source, size, sha256, deadline):
    """Verify the stored ZIP layout, full digest and manifest index without extracting it."""
    expected = {"bytes": size, "sha256": sha256}
    with source.open("rb") as handle:
        if stream_record(handle, size, deadline) != expected or size < ZIP_END.size:
            raise Refused("archive_mismatch")
        # Bound the central directory allocation before passing the ZIP to zipfile.
        handle.seek(-ZIP_END.size, os.SEEK_END)
        signature, disk, start_disk, disk_count, count, length, offset, comment = ZIP_END.unpack(
            handle.read(ZIP_END.size))
        if (signature != b"PK\x05\x06" or disk or start_disk or comment or disk_count != count
                or not 2 <= count <= MAX_ENTRIES or length > 128 * count
                or length + offset + ZIP_END.size != size):
            raise Refused("archive_mismatch")
        with ZipFile(handle) as archive:
            entries = archive.infolist()
            if len(entries) != count or sum(i.file_size for i in entries) > MAX_CONTENT_BYTES:
                raise Refused("archive_mismatch")
            index, documents = {}, {}
            for entry in entries:
                name = entry.filename
                is_document = name in ("manifest.json", "course.json")
                bound = MAX_JSON_BYTES if is_document else MAX_ENTRY_BYTES
                if ((not is_document and not matches(ASSET, name)) or name != entry.orig_filename
                        or name in index or name in documents or entry.flag_bits
                        or entry.compress_type != ZIP_STORED or entry.file_size != entry.compress_size
                        or not 0 < entry.file_size <= bound or entry.external_attr >> 28 not in (0, 8)):
                    raise Refused("archive_mismatch")
                with archive.open(entry) as item:
                    if is_document:
                        blob = item.read(bound + 1)
                        document = json.loads(blob, object_pairs_hook=unique_keys)
                        if not isinstance(document, dict) or canonical(document) != blob:
                            raise Refused("archive_mismatch")
                        documents[name] = document
                        record = {"bytes": len(blob), "sha256": hashlib.sha256(blob).hexdigest()}
                    else:
                        record = stream_record(item, bound, deadline)
                        if name != "assets/" + record["sha256"]:
                            raise Refused("archive_mismatch")
                if name != "manifest.json":
                    index[name] = record
    manifest = documents["manifest.json"]
    course = documents["course.json"]
    if (manifest.keys() != MANIFEST_KEYS or manifest["format"] != "learnhouse-course-package"
            or type(manifest["schema_version"]) is not int or manifest["schema_version"] != 1
            or not matches(IDENTIFIER, manifest["org_uuid"]) or not matches(COURSE, manifest["course_uuid"])
            or not matches(UUID, manifest["version"]) or manifest["course_uuid"] != course.get("course_uuid")
            or not isinstance(course.get("name"), str) or not course["name"]
            or any(type(manifest[key]) is not bool or manifest[key] is not course.get(key)
                   for key in ("published", "public"))
            or canonical(manifest["files"]) != canonical(index)
            or manifest["content_sha256"] != hashlib.sha256(canonical(index)).hexdigest()
            or not matches(SHA256, manifest["revision"])):
        raise Refused("archive_mismatch")
    exported_at = datetime.fromisoformat(manifest["exported_at"])
    if exported_at.utcoffset() is None or (created_at := exported_at.timestamp()) <= 0:
        raise Refused("archive_mismatch")
    check_deadline(deadline)
    return {key: manifest[key] for key in ("org_uuid", "course_uuid", "version", "revision", "content_sha256")} | {
        "course_name": course["name"], "created_at": created_at, "size": size, "sha256": sha256,
    }


def verify_identity(metadata, request):
    if metadata["org_uuid"] != request["org_uuid"]:
        raise Refused("scope_mismatch")
    if any(metadata[key] != request[key] for key in ("course_uuid", "course_name", "version")):
        raise Refused("archive_mismatch")


def error_code(error, transport):
    if isinstance(error, Refused):
        return str(error)
    if isinstance(error, transport.TransportError):
        reasons = {
            "archive_scope_refused": "scope_mismatch", "archive_permissions_refused": "permission_denied",
            "archive_version_missing": "missing_file", "archive_collision": "duplicate_file",
            "archive_capacity_insufficient": "storage_full", "archive_source_refused": "archive_mismatch",
            "archive_version_conflict": "archive_mismatch", "archive_readback_mismatch": "archive_mismatch",
            "archive_metadata_invalid": "scope_mismatch", "timeout": "transfer_timeout",
        }
        if error.reason in reasons:
            return reasons[error.reason]
        classes = set(error.classes)
        if "storage_quota" in classes:
            return "storage_full"
        if classes & {"timeout", "deadline"}:
            return "transfer_timeout"
        if error.reason == "rate_limited":
            return "transfer_failed"
        if classes & {"permission", "invalid_grant", "invalid_client"} or error.status in ("401", "403"):
            return "permission_denied"
        if error.status in ("404", "410"):
            return "missing_file"
    if isinstance(error, OSError):
        if error.errno in (errno.ENOSPC, errno.EDQUOT):
            return "storage_full"
        if error.errno in (errno.EACCES, errno.EPERM):
            return "permission_denied"
        if error.errno in (errno.ELOOP, errno.ENOTDIR):
            return "scope_mismatch"
        if error.errno == errno.ENOENT:
            return "missing_file"
    if isinstance(error, (BadZipFile, ValueError, TypeError, KeyError, OverflowError, RecursionError)):
        return "archive_mismatch"
    return "transfer_failed"


def log(reason):
    print(json.dumps({"stage": "package_drive", "reason": reason}), file=sys.stderr, flush=True)


class PackageDrive:
    def __init__(self, transport, destinations, *, config, binary, scratch):
        self.transport, self.destinations = transport, destinations
        self.config, self.binary, self.scratch = str(config), str(binary), scratch

    def reader(self, scope, org, deadline):
        return self.transport.CourseArchiveReader(scope, organization_id=org, deadline=deadline,
                                                  config=self.config, binary=self.binary)

    def transfer(self, fd, request, deadline):
        org, version = request["org_uuid"], request["version"]
        location = self.destinations.get(org)
        category, year = request["category"], request["year"]
        course, title = request["course_uuid"], request["course_name"]
        if (location is None or request["destination"] != location[0] or not matches(COURSE, course)
                or not isinstance(title, str) or category not in ("annual", "newhire")
                or (category == "annual" and year is not None)
                or (category == "newhire" and (type(year) is not int or not 1900 <= year <= 9999))):
            raise Refused("scope_mismatch")
        size, sha256, file_id = (request[key] for key in ("size", "sha256", "drive_file_id"))
        saving = request["kind"] == "save"
        if (saving and file_id is not None) or (not saving and not matches(IDENTIFIER, file_id)):
            raise Refused("scope_mismatch")
        if not 0 < size <= MAX_BYTES:
            raise Refused("archive_mismatch")
        names = folder_names(course, title, category, year)
        _, scope = location
        with tempfile.TemporaryDirectory(prefix="package-", dir=self.scratch) as temp:
            target = Path(temp) / "package.zip"
            if saving:
                with regular_file(fd, "upload.zip", size) as source, target.open("xb") as output:
                    if stream_record(source, size, deadline, output) != {"bytes": size, "sha256": sha256}:
                        raise Refused("archive_mismatch")
                verify_identity(archive_metadata(target, size, sha256, deadline), request)
                client = self.transport.CourseArchiveWriter(scope, organization_id=org, deadline=deadline,
                                                            config=self.config, binary=self.binary, work_dir=temp)
                parents = scoped_folder(client, names, create=True)
                return readback_id(client.save(parents, version, target.name), size, sha256)

            if regular_exists(fd, "upload.zip"):
                raise Refused("scope_mismatch")
            client = self.reader(scope, org, deadline)
            parents = scoped_folder(client, names)
            readback = read_archive(client, parents, version, target, size, sha256, file_id, deadline)
            verify_identity(archive_metadata(target, size, sha256, deadline), request)
            with target.open("rb") as source, atomic_output(fd, "download.zip", deadline=deadline) as output:
                if stream_record(source, size, deadline, output) != {"bytes": size, "sha256": sha256}:
                    raise Refused("archive_mismatch")
            return readback

    def process(self, fd, operation_id, lease):
        if regular_exists(fd, "result.json"):
            return
        request = load_request(fd, operation_id, lease)
        with suppress(FileNotFoundError):
            os.unlink(".download.zip.drive-tmp", dir_fd=fd)
        result = {key: request[key] for key in RECEIPT_FIELDS} | {"drive_file_id": None, "error": None}
        deadline = None
        try:
            deadline = request_deadline(request)
            file_id = self.transfer(fd, request, deadline)
            check_deadline(deadline)
        except Exception as error:
            result["error"] = ("transfer_timeout" if deadline is not None and time.monotonic() >= deadline
                               else error_code(error, self.transport))
        else:
            result["drive_file_id"] = file_id
            try:
                with atomic_output(fd, "result.json", deadline=deadline) as output:
                    output.write(canonical(result))
            except Refused as error:
                if str(error) != "transfer_timeout":
                    raise
                result.update(drive_file_id=None, error="transfer_timeout")
            else:
                log("verified")
                return
        with atomic_output(fd, "result.json") as output:
            output.write(canonical(result))
        log(result["error"])

    def scan(self, root_fd):
        for operation_id in sorted(os.listdir(root_fd)):
            if not matches(UUID, operation_id):
                continue
            try:
                with directory(operation_id, parent=root_fd) as operation_fd:
                    for lease in sorted(os.listdir(operation_fd)):
                        if not matches(UUID, lease):
                            continue
                        try:
                            with directory(lease, parent=operation_fd) as fd:
                                self.process(fd, operation_id, lease)
                        except Exception as error:
                            log(error_code(error, self.transport))
            except OSError as error:
                log(error_code(error, self.transport))

    def recovery_nodes(self, client, parents, report, deadline):
        """Yield visible children. Count a branch refused by the transport as one omission."""
        try:
            return client().list_entries(parents)
        except Exception as error:
            check_deadline(deadline)
            reason = error_code(error, self.transport)
            if reason == "transfer_timeout":
                raise Refused("transfer_timeout") from None
            log(reason)
            report["quarantined"] += 1
            return ()

    def recover(self, deadline):
        report = {"versions": [], "quarantined": 0}
        versions, file_ids = Counter(), Counter()
        for org, (destination, scope) in self.destinations.items():
            check_deadline(deadline)
            # Each traversal and read gets a fresh transport budget. The outer
            # deadline covers the entire run, including courses with many versions.
            def client(scope=scope, org=org):
                check_deadline(deadline)
                return self.reader(scope, org, min(deadline, time.monotonic() + 840))

            for path, category, year, entry in self.recovery_candidates(client, report, deadline):
                version, file_id = entry["version"], entry["id"]
                versions[(org, version)] += 1
                file_ids[file_id] += 1
                try:
                    row = self.recover_version(client(), path, org, destination, category, year, entry,
                                               min(deadline, time.monotonic() + 840))
                except Exception as error:
                    check_deadline(deadline)
                    reason = error_code(error, self.transport)
                    if reason == "transfer_timeout":
                        raise Refused("transfer_timeout") from None
                    log(reason)
                    report["quarantined"] += 1
                else:
                    report["versions"].append(row)
        rows = report["versions"]
        unique = [row for row in rows
                  if versions[(row["org_uuid"], row["version"])] == file_ids[row["drive_file_id"]] == 1]
        report["quarantined"] += len(rows) - len(unique)
        report["versions"] = sorted(unique, key=lambda row: (row["created_at"], row["version"]))
        check_deadline(deadline)
        return report

    def recovery_candidates(self, client, report, deadline):
        levels = {label: category for category, label in CLASSIFICATIONS.items()}
        for branch in self.recovery_nodes(client, (), report, deadline):
            category = levels.get(branch["name"])
            if branch["kind"] != "folder" or category is None:
                report["quarantined"] += 1
                continue
            path = ((branch["name"], branch["id"]),)
            if category == "annual":
                yield from self.recovery_courses(client, path, category, None, report, deadline)
                continue
            for year_folder in self.recovery_nodes(client, path, report, deadline):
                label = year_folder["name"]
                if year_folder["kind"] != "folder" or not matches(YEAR, label):
                    report["quarantined"] += 1
                    continue
                year_path = (*path, (label, year_folder["id"]))
                yield from self.recovery_courses(client, year_path, category, int(label[:4]), report, deadline)

    def recovery_courses(self, client, parents, category, year, report, deadline):
        for course in self.recovery_nodes(client, parents, report, deadline):
            if course["kind"] != "folder":
                report["quarantined"] += 1
                continue
            path = (*parents, (course["name"], course["id"]))
            for entry in self.recovery_nodes(client, path, report, deadline):
                if entry["kind"] == "zip":
                    yield path, category, year, entry
                else:
                    report["quarantined"] += 1

    def recover_version(self, client, path, org, destination, category, year, entry, deadline):
        size, sha256, version, file_id = (entry[key] for key in ("bytes", "sha256", "version", "id"))
        if (not 0 < size <= MAX_BYTES or not matches(UUID, version) or not matches(SHA256, sha256)
                or not matches(IDENTIFIER, file_id) or entry["name"] != f"v-{version}-{sha256}.zip"):
            raise Refused("archive_mismatch")
        with tempfile.TemporaryDirectory(prefix="package-recover-", dir=self.scratch) as temp:
            target = Path(temp) / "package.zip"
            read_archive(client, path, version, target, size, sha256, file_id, deadline)
            metadata = archive_metadata(target, size, sha256, deadline)
        if (metadata["org_uuid"] != org or metadata["version"] != version
                or folder_names(metadata["course_uuid"], metadata["course_name"], category, year)
                != tuple(name for name, _ in path)):
            raise Refused("scope_mismatch")
        return metadata | {"category": category, "year": year, "destination": destination, "drive_file_id": file_id}


def write_recovery(path, report):
    """Publish a new private file atomically, retaining any prior report."""
    data = canonical(report) + b"\n"
    if len(data) > MAX_JSON_BYTES:
        raise Refused("archive_mismatch")
    with directory(path.parent) as fd:
        temporary = f".package-recovery-{os.urandom(12).hex()}.tmp"
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                               0o600, dir_fd=fd), "wb") as output:
            try:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
                os.link(temporary, path.name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            finally:
                os.unlink(temporary, dir_fd=fd)
        os.fsync(fd)


def main(argv=None):
    class Parser(argparse.ArgumentParser):
        def error(self, message):
            raise Refused("scope_mismatch")

    parser = Parser()
    parser.add_argument("--root", type=Path, default=Path("/exchange"))
    parser.add_argument("--scratch", type=Path, default=Path("/work"))
    parser.add_argument("--destinations", type=Path, default=Path("/destinations/allowlist.json"))
    parser.add_argument("--config", type=Path, default=Path("/auth/rclone.conf"))
    parser.add_argument("--rclone", type=Path, default=Path("/work/rclone"))
    parser.add_argument("--recover", type=Path, metavar="OUTPUT")
    parser.add_argument("--recover-seconds", type=int, default=86400)
    try:
        import drive_transport as transport

        args = parser.parse_args(argv)
        os.umask(0o077)
        with directory(args.scratch), directory(args.root) as root_fd:
            fcntl.flock(root_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            service = PackageDrive(transport, load_destinations(args.destinations, transport),
                                   config=args.config, binary=args.rclone, scratch=args.scratch)
            if args.recover is None:
                service.scan(root_fd)
            else:
                if (not args.recover.is_absolute() or ".." in args.recover.parts
                        or args.recover.is_relative_to(args.root)):
                    raise Refused("scope_mismatch")
                if args.recover_seconds < 1:
                    raise Refused("invalid_recovery_duration")
                try:
                    report = service.recover(time.monotonic() + args.recover_seconds)
                except Refused as error:
                    if str(error) == "transfer_timeout":
                        log("recovery_incomplete")
                        return 3
                    raise
                write_recovery(args.recover, report)
                log("recovery_written")
        return 0
    except BlockingIOError:
        log("busy")
        return 3 if args.recover else 0
    except Exception as error:
        log(str(error) if isinstance(error, Refused) else "transfer_failed")
        return 2


if __name__ == "__main__":
    sys.exit(main())
