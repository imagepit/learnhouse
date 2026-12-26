"""Local package transfer and deployment tests, without access to Drive or platform Git."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
from typing import NamedTuple
import unittest
from unittest.mock import patch
from uuid import uuid4

import package_drive as drive
import render as daily
import render_packages as packages

REPO = Path(os.environ.get("LEARNHOUSE_APP_CHECKOUT", Path(__file__).resolve().parents[2]))
spec = importlib.util.spec_from_file_location(
    "package_format", REPO / "apps/api/src/services/courses/transfer/package_format.py")
package_format = importlib.util.module_from_spec(spec)
spec.loader.exec_module(package_format)

ORG = "org_test"
COURSE = "course_train"
OWNER = "owner@example.invalid"
DAILY_JOBS = ("capture.yaml", "drive.yaml")


class Scope(NamedTuple):
    organization_id: str
    root_id: str
    root_parent_id: str
    owner_email: str


class TransportError(Exception):
    def __init__(self, reason, *, classes=(), status=None):
        self.reason, self.classes, self.status = reason, classes, status


class FakeArchive:
    """A fake implementing the pinned public CourseArchiveReader and Writer methods."""

    CourseArchiveScope = Scope
    TransportError = TransportError

    def __init__(self):
        self.folders = {(): {}}
        self.payloads = {}
        self.save_failure = None
        self.corrupt = False
        self.interrupt = False
        self.uploads = 0
        self.read_ids = []

    def CourseArchiveReader(self, scope, *, organization_id, **options):
        if organization_id != scope.organization_id:
            raise TransportError("archive_scope_refused")
        return self

    def CourseArchiveWriter(self, scope, *, work_dir, **options):
        self.work_dir = Path(work_dir)
        return self.CourseArchiveReader(scope, **options)

    def list_entries(self, parents=()):
        return list(self.folders[parents].values())

    def ensure_folder(self, parents, name):
        entry = self.folders[parents].setdefault(name, dict(kind="folder", name=name, id=uuid4().hex))
        self.folders.setdefault((*parents, (name, entry["id"])), {})
        return entry["id"]

    def save(self, parents, version, filename):
        payload = (self.work_dir / filename).read_bytes()
        sha256 = hashlib.sha256(payload).hexdigest()
        rows = self.folders[parents]
        existing = [row for row in rows.values() if row.get("version") == version]
        if len(existing) > 1:
            raise TransportError("archive_collision")
        if self.save_failure:
            raise self.save_failure
        if not existing:
            name = f"v-{version}-{sha256}.zip"
            file_id = uuid4().hex
            rows[name] = dict(kind="zip", name=name, id=file_id, version=version, sha256=sha256,
                              bytes=len(payload))
            self.payloads[file_id] = payload
            self.uploads += 1
            if self.interrupt:
                self.interrupt = False
                raise KeyboardInterrupt
        return self.read_version(parents, version, size=len(payload), sha256=sha256)

    def read_version(self, parents, version, *, size, sha256, file_id=None, sink=None):
        self.read_ids.append(file_id)
        rows = [row for row in self.folders[parents].values() if row.get("version") == version]
        if not rows:
            raise TransportError("archive_version_missing")
        if len(rows) != 1:
            raise TransportError("archive_collision")
        row = rows[0]
        if (row["bytes"] != size or row["sha256"] != sha256
                or (file_id is not None and row["id"] != file_id)):
            raise TransportError("archive_version_conflict")
        payload = self.payloads[row["id"]]
        if self.corrupt or hashlib.sha256(payload).hexdigest() != sha256:
            raise TransportError("archive_readback_mismatch")
        if sink is not None:
            sink.write(payload)
        return {key: row[key] for key in ("id", "bytes", "sha256")}


class ExchangeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name).resolve()
        self.root, self.scratch = base / "exchange", base / "scratch"
        self.root.mkdir()
        self.scratch.mkdir()
        self.fake = FakeArchive()
        self.destinations = {ORG: ("training", Scope(ORG, "archive", "parent", OWNER))}
        self.service = drive.PackageDrive(self.fake, self.destinations, config="test", binary="test",
                                          scratch=self.scratch)

    def archive(self, version, name, *, org=ORG):
        return package_format.build_package(
            dict(course_uuid=COURSE, name=name, published=True, public=False), {},
            org_uuid=org, version=version, revision="a" * 64, exported_at="2027-02-03T00:00:00+00:00",
        )

    def stage(self, version, name, *, kind="save", payload=None, file_id=None, **changes):
        operation, lease = str(uuid4()), str(uuid4())
        path = self.root / operation / lease
        path.parent.mkdir()
        temporary = path.with_name("." + lease)
        temporary.mkdir()
        if payload is None:
            payload = self.archive(version, name)
        request = dict(schema=1, operation_id=operation, lease=lease, lease_until=time.time() + 750,
                       org_uuid=ORG, course_uuid=COURSE, course_name=name, version=version,
                       category="annual", year=None, destination="training", kind=kind,
                       size=len(payload), sha256=hashlib.sha256(payload).hexdigest(), drive_file_id=file_id)
        request.update(changes)
        (temporary / "request.json").write_text(json.dumps(request))
        if kind == "save":
            (temporary / "upload.zip").write_bytes(payload)
        temporary.rename(path)
        return path, request

    def scan(self):
        with redirect_stderr(io.StringIO()) as logs, drive.directory(self.root) as fd:
            self.service.scan(fd)
        self.assertFalse(list(self.scratch.iterdir()))
        return logs.getvalue()

    def receipt(self, path, request, *, error=None):
        result = json.loads((path / "result.json").read_bytes())
        self.assertEqual(result.keys(), {*drive.RECEIPT_FIELDS, "drive_file_id", "error"})
        self.assertEqual({key: result[key] for key in drive.RECEIPT_FIELDS},
                         {key: request[key] for key in drive.RECEIPT_FIELDS})
        self.assertEqual(result["error"], error)
        if error:
            self.assertIsNone(result["drive_file_id"])
        else:
            self.assertTrue(result["drive_file_id"])
        self.assertFalse(list(path.glob("*.drive-tmp")))
        return result["drive_file_id"]

    @unittest.skipUnless(os.getenv("LEARNHOUSE_PLATFORM_CHECKOUT"), "needs local platform checkout")
    def test_rebuild_sixty_versions_using_the_pinned_transport(self):
        from types import ModuleType
        transport = ModuleType("pinned_transport")
        exec(compile(packages.load_transport(os.environ["LEARNHOUSE_PLATFORM_CHECKOUT"]),
                     "drive_transport.py", "exec"), transport.__dict__)
        scope = transport.CourseArchiveScope(ORG, "archive", "parent", OWNER)
        self.service = drive.PackageDrive(transport, {ORG: ("training", scope)}, config="unused",
                                          binary="unused", scratch=self.scratch)
        tree, files = {}, {}

        def folder(parent, key, name):
            tree.setdefault(parent, []).append({
                "parents": [parent], "id": key, "name": name, "mimeType": transport.ARCHIVE_FOLDER,
                "owners": [{"me": True, "emailAddress": OWNER, "permissionId": "owner"}],
                "permissions": [{"type": "user", "id": "owner", "role": "owner"}],
                "permissionIds": ["owner"],
            })
            return tree[parent][-1]

        folder("parent", "archive", transport.ARCHIVE_ROOT_NAME)
        branch, course = drive.folder_names(COURSE, "Lesson", "annual", None)
        folder("archive", "branch", branch)
        folder("branch", "course", course)
        for index in range(60):
            version, key = str(uuid4()), f"file-{index}"
            data = files[key] = self.archive(version, "Lesson")
            row = folder("course", key, f"v-{version}-{hashlib.sha256(data).hexdigest()}.zip")
            row.update(mimeType="application/zip", size=str(len(data)))

        clock = [1.0]

        def command(_client, args, sink, maximum, deadline, op, readonly):
            self.assertTrue(readonly)
            clock[0] += 1.5
            if op == "query":
                parent = args[2].split("=")[1][:-1]
                sink.write(json.dumps(tree[parent]).encode())
            else:
                self.assertEqual(op, "copyid")
                Path(args[4]).write_bytes(files[args[3]])

        with patch.object(transport.Transport, "_once", command), \
                patch.object(time, "monotonic", lambda: clock[0]), \
                patch.object(time, "sleep", lambda delay: clock.__setitem__(0, clock[0] + delay)):
            with self.assertRaisesRegex(drive.Refused, "transfer_timeout"):
                self.service.recover(clock[0] + 40)
            report = self.service.recover(clock[0] + 86400)
        self.assertGreater(clock[0], 840)
        self.assertEqual(report["quarantined"], 0)
        self.assertEqual(len(report["versions"]), 60)

    def test_save_rename_read_old_version_and_recovery(self):
        v1, v2 = str(uuid4()), str(uuid4())
        name1, name2 = "TypeScript 基礎 / 旧版", "TypeScript 改訂"
        first, initial = self.stage(v1, name1)
        second, updated = self.stage(v2, name2, category="newhire", year=2027)
        self.scan()
        first_id, second_id = self.receipt(first, initial), self.receipt(second, updated)
        self.assertNotEqual(first_id, second_id)
        for kind in ("check", "restore"):
            path, request = self.stage(v1, name1, kind=kind, file_id=first_id)
            self.scan()
            self.assertEqual(self.receipt(path, request), first_id)
            self.assertEqual((path / "download.zip").read_bytes(), self.archive(v1, name1))
            self.assertEqual(self.fake.read_ids[-1], first_id)
        report = self.service.recover(time.monotonic() + 5)
        self.assertEqual(report["quarantined"], 0)
        rows = {row["version"]: row for row in report["versions"]}
        self.assertEqual(rows.keys(), {v1, v2})
        self.assertEqual(rows[v1].keys(), {
            "org_uuid", "course_uuid", "course_name", "version", "revision", "created_at", "category",
            "year", "destination", "size", "sha256", "content_sha256", "drive_file_id",
        })
        self.assertEqual(rows[v1]["course_name"], name1)
        self.assertEqual(rows[v1]["revision"], "a" * 64)
        self.assertEqual(rows[v2]["year"], 2027)
        self.assertEqual(rows[v2]["created_at"], 1801612800)
        output = self.root.parent / "recovery.json"
        drive.write_recovery(output, report)
        self.assertEqual(json.loads(output.read_bytes()), report)
        with self.assertRaises(FileExistsError):
            drive.write_recovery(output, {"versions": [], "quarantined": 0})
        self.assertEqual(json.loads(output.read_bytes()), report)
        self.assertEqual(output.stat().st_mode & 0o777, 0o600)

    def test_lost_response_then_resend_does_not_upload_twice(self):
        version = str(uuid4())
        first, initial = self.stage(version, "Training")
        self.fake.interrupt = True
        with self.assertRaises(KeyboardInterrupt):
            self.scan()
        self.assertFalse((first / "result.json").exists())
        self.assertFalse(list(self.scratch.iterdir()))
        self.scan()
        file_id = self.receipt(first, initial)
        again, request = self.stage(version, "Training")
        self.scan()
        self.assertEqual(self.receipt(again, request), file_id)
        self.assertEqual(self.fake.uploads, 1)

    def test_readback_and_transport_errors_return_fixed_reasons(self):
        version = str(uuid4())
        first, initial = self.stage(version, "Training")
        self.scan()
        file_id = self.receipt(first, initial)
        for reason, injected in (
            ("storage_full", TransportError("client_failed", classes=("storage_quota",))),
            ("permission_denied", TransportError("archive_permissions_refused")),
            ("duplicate_file", TransportError("archive_collision")),
            ("transfer_failed", RuntimeError("private-client-output")),
        ):
            with self.subTest(reason=reason):
                path, request = self.stage(str(uuid4()), "Training")
                (path / ".download.zip.drive-tmp").write_bytes(b"interrupted download")
                self.fake.save_failure = injected
                logs = self.scan()
                self.receipt(path, request, error=reason)
                self.assertNotIn("private-client-output", logs)
        missing, request = self.stage(str(uuid4()), "Training", kind="check", file_id=file_id)
        self.scan()
        self.receipt(missing, request, error="missing_file")
        wrong_id, request = self.stage(version, "Training", kind="check", file_id="unverified-id")
        self.scan()
        self.receipt(wrong_id, request, error="archive_mismatch")
        self.fake.corrupt = True
        corrupt, request = self.stage(version, "Training", kind="restore", file_id=file_id)
        self.scan()
        self.receipt(corrupt, request, error="archive_mismatch")
        self.assertFalse((corrupt / "download.zip").exists())

    def test_scope_deadline_bounds_and_links_are_checked_before_drive_access(self):
        version, name = str(uuid4()), "Training"
        cases = (
            ({"destination": "different"}, "scope_mismatch"),
            ({"year": 2027}, "scope_mismatch"),
            ({"org_uuid": "org_other"}, "scope_mismatch"),
            ({"lease_until": time.time() - 10}, "transfer_timeout"),
            ({"lease_until": time.time() + 1800}, "scope_mismatch"),
            ({"size": drive.MAX_BYTES + 1}, "archive_mismatch"),
            ({"sha256": "b" * 64}, "archive_mismatch"),
            ({"payload": self.archive(version, name, org="org_other")}, "scope_mismatch"),
        )
        for kwargs, reason in cases:
            path, request = self.stage(version, name, **kwargs)
            self.scan()
            self.receipt(path, request, error=reason)
        path, request = self.stage(version, name)
        private = self.root.parent / "private.zip"
        (path / "upload.zip").rename(private)
        os.link(private, path / "upload.zip")
        self.scan()
        self.receipt(path, request, error="archive_mismatch")
        self.assertEqual(private.read_bytes(), self.archive(version, name))
        linked_dir = self.root / str(uuid4())
        linked_dir.symlink_to(path.parent, target_is_directory=True)
        pending = self.root / str(uuid4()) / ("." + str(uuid4()))
        pending.mkdir(parents=True)
        self.scan()
        self.assertFalse((pending / "result.json").exists())
        self.assertEqual(self.fake.folders, {(): {}})

    def test_recovery_counts_corrupt_and_duplicate_files_without_writes(self):
        good, corrupt, duplicate = (str(uuid4()) for _ in range(3))
        for version, name in ((good, "Good"), (corrupt, "Corrupt"), (duplicate, "Case A"), (duplicate, "Case B")):
            path, request = self.stage(version, name)
            self.scan()
            file_id = self.receipt(path, request)
            if version == corrupt:
                self.fake.payloads[file_id] += b"changed"
        files_before = self.fake.payloads.copy()
        with redirect_stderr(io.StringIO()):
            report = self.service.recover(time.monotonic() + 5)
        self.assertEqual(report["quarantined"], 3)
        self.assertEqual([row["version"] for row in report["versions"]], [good])
        self.assertEqual(self.fake.payloads, files_before)


class RenderTest(unittest.TestCase):
    def setUp(self):
        self.args = SimpleNamespace(
            api_image="example.invalid/app@sha256:" + "a" * 64,
            drive_image="example.invalid/drive@sha256:" + "b" * 64,
            api_config_map="test-config", api_workdir="/app/api", exchange_node="test-node",
            platform_checkout="mock-platform", enable_app=False, enable_drive=False,
        )

    def daily_render(self, *, enable):
        claim = {"status": {"phase": "Bound"}, "metadata": {"uid": "fake"},
                 "spec": {"volumeName": "fake-pv"}}
        volume = {
            "status": {"phase": "Bound"}, "metadata": {"name": "fake-pv"},
            "spec": {
                "storageClassName": "standard",
                "claimRef": {"name": daily.CLAIM, "namespace": daily.NAMESPACE, "uid": "fake"},
                "hostPath": {"path": "/var/local-path-provisioner/fake-pv_learnhouse_" + daily.CLAIM},
                "nodeAffinity": {"required": {"nodeSelectorTerms": [
                    {"matchExpressions": [{"key": "kubernetes.io/hostname", "operator": "In",
                                           "values": ["fake-node"]}]},
                ]}},
            },
        }
        # Exercise the existing enable switch with local YAML without executing kubectl.
        local_yaml = "---\n".join((packages.DIRECTORY / name).read_text() for name in DAILY_JOBS)
        with patch.object(daily.subprocess, "check_output",
                          side_effect=(json.dumps(claim), json.dumps(volume), local_yaml)), \
                patch.object(daily.sys, "argv", ["render.py"] + (["--enable"] if enable else [])), \
                redirect_stdout(io.StringIO()) as output:
            daily.main()
        return output.getvalue()

    def test_render_uses_exact_platform_commit_and_independent_enable_switches(self):
        for app, transfer in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(app=app, drive=transfer):
                self.args.enable_app, self.args.enable_drive = app, transfer
                with patch.object(packages.subprocess, "check_output", return_value=b"ORIGINAL = True\n") as git:
                    manifest = packages.render(self.args)
                jobs = manifest.split("---\n")
                self.assertEqual(len(jobs), 3)
                self.assertIn("name: learnhouse-package-app\n  namespace: learnhouse", jobs[0])
                self.assertIn("name: learnhouse-package-drive\n  namespace: plane", jobs[1])
                self.assertIn(f"suspend: {str(not app).lower()}", jobs[0])
                self.assertIn(f"suspend: {str(not transfer).lower()}", jobs[1])
                for job in jobs[:2]:
                    self.assertIn("concurrencyPolicy: Forbid", job)
                    self.assertIn('schedule: "* * * * *"', job)
                    self.assertIn("path: /var/lib/learnhouse-package-exchange", job)
                    self.assertIn('velero.io/exclude-from-backup: "true"', job)
                self.assertNotIn("learnhouse-backup-", manifest)
                self.assertNotIn("outline-backup-drive-production", jobs[0])
                init = jobs[1].split("initContainers:", 1)[1].split("containers:", 1)[0]
                self.assertIn("rclone/rclone:1.75.1@sha256:", init)
                self.assertNotIn("credential", init)
                self.assertNotIn("exchange", init)
                self.assertIn("mountPath: /opt/bin, readOnly: true", jobs[1])
                self.assertIn("--rclone /opt/bin/rclone", jobs[1])
                self.assertNotIn("learnhouse-env", jobs[1])
                self.assertNotIn("persistentVolumeClaim", jobs[1])
                self.assertIn("outline-backup-drive-production", jobs[1])
                self.assertIn("drive_transport.py: |\n    ORIGINAL = True", jobs[2])
                expected = "e558d21308ecfbf0b626130f99ba884950270c5c:backup/drive_transport.py"
                self.assertEqual(git.call_args.args[0][-1], expected)
        for enabled in (False, True):
            manifest = self.daily_render(enable=enabled)
            self.assertEqual(manifest.count(f"suspend: {str(not enabled).lower()}"), 2)
            self.assertNotIn("learnhouse-package-", manifest)


if __name__ == "__main__":
    unittest.main()
