from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

import backup


class CaptureTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.staging = self.root / 'staging'
        self.source = self.root / 'source'
        self.staging.mkdir()
        self.source.mkdir()
        self.file = self.source / 'file.png'
        self.file.write_bytes(b'example content')
        self.now = datetime.now(timezone.utc)

    def command(self, args, reason):
        if args[0] == 'pg_dump':
            Path(args[-1]).write_bytes(b'example dump')

    def test_captures_database_and_content_without_catalog(self):
        with patch.object(backup, 'run', self.command), patch.object(backup, 'emit'):
            backup.capture(self.staging, self.source, self.now)
        name = backup.select(self.staging, self.now + timedelta(seconds=1), None)
        generation = self.staging / name
        data = backup.marker((generation / backup.COMPLETE).read_bytes(), name)
        self.assertEqual(data['schema'], backup.SCHEMA)
        self.assertNotIn('catalogEntries', data)
        self.assertEqual(data['contentFiles'], 1)
        self.assertEqual(data['archive'], backup.record(generation / backup.ARCHIVE))
        with tarfile.open(generation / backup.ARCHIVE) as archive:
            restored = self.root / 'restored'
            expected = backup.extract_archive(archive, restored)
            self.assertEqual(backup.inventory(restored / 'content'), expected)
            self.assertEqual(expected, backup.inventory(self.source))
            self.assertEqual(set(archive.getnames()), {backup.DB, 'content', 'content/file.png'})

    def test_can_extract_a_legacy_archive_and_read_its_marker(self):
        catalog = self.root / backup.CATALOG
        catalog.write_text(json.dumps({'version': 1, 'images': [{}]}))
        dump = self.root / backup.DB
        dump.write_bytes(b'legacy dump')
        payload = self.root / backup.ARCHIVE
        with tarfile.open(payload, 'w:gz') as archive:
            archive.add(dump, backup.DB)
            archive.add(catalog, backup.CATALOG)
            archive.add(self.source, 'content')
        name = 'learnhouse-20261209T210000Z-0123456789ab'
        legacy = dict(schema=backup.LEGACY_SCHEMA, generation=name, archive=backup.record(payload),
                      contentFiles=1, catalogEntries=1)
        self.assertEqual(backup.marker(json.dumps(legacy), name), legacy)
        with tarfile.open(payload) as archive:
            restored = self.root / 'legacy'
            self.assertEqual(backup.extract_archive(archive, restored, legacy=True), backup.inventory(self.source))
            self.assertEqual(backup.catalog_count((restored / backup.CATALOG).read_bytes()), 1)
            with self.assertRaisesRegex(backup.BackupError, 'unexpected_archive_member'):
                backup.archive_inventory(archive)

    def test_drive_reader_verifies_and_restores_both_generations(self):
        name = 'learnhouse-20261209T210000Z-0123456789ab'
        folder = self.root / 'remote'
        folder.mkdir()
        dump = self.root / backup.DB
        dump.write_bytes(b'database contents')
        catalog = self.root / backup.CATALOG
        catalog.write_text(json.dumps({'version': 1, 'images': [{}]}))
        drive = backup.Drive(Mock(), read_only=True)

        def download(_folder, filename, maximum, output):
            path = folder / filename
            self.assertLessEqual(path.stat().st_size, maximum)
            output.write(path.read_bytes())
            return backup.record(path)

        def restore(dump_file, _target):
            self.assertEqual(dump_file.read_bytes(), dump.read_bytes())
            return {"activityCount": 1}

        for schema in (backup.LEGACY_SCHEMA, backup.SCHEMA):
            with self.subTest(schema=schema):
                payload = folder / backup.ARCHIVE
                with tarfile.open(payload, 'w:gz') as archive:
                    archive.add(dump, backup.DB)
                    archive.add(self.source, 'content')
                    if schema == backup.LEGACY_SCHEMA:
                        archive.add(catalog, backup.CATALOG)
                metadata = dict(schema=schema, generation=name, archive=backup.record(payload), contentFiles=1)
                if schema == backup.LEGACY_SCHEMA:
                    metadata['catalogEntries'] = 1
                (folder / backup.COMPLETE).write_text(json.dumps(metadata))
                files = {}
                for path in folder.iterdir():
                    record = backup.record(path)
                    files[path.name] = {'size': str(record['bytes']), 'sha256Checksum': record['sha256']}
                with (patch.object(drive, 'destination', return_value='parent'),
                      patch.object(drive, 'folder', return_value='generation'),
                      patch.object(drive, 'files', return_value=files),
                      patch.object(drive, 'download', side_effect=download),
                      patch.object(backup, 'restore_database', side_effect=restore) as restored,
                      patch.object(backup, 'emit') as emitted):
                    drive.verify_drive(name)
                    drive.restore_check(name, self.root)
                    emitted.assert_any_call('verify-drive', 'verified', folderId='generation', **metadata)
                    emitted.assert_any_call('restore', 'verified', generation=name, contentFiles=1, activityCount=1)
                    restored.assert_called_once()

    def test_change_during_database_dump_does_not_publish(self):
        def change(args, reason):
            self.command(args, reason)
            if args[0] == 'pg_dump':
                self.file.write_bytes(b'changed')

        with patch.object(backup, 'run', change):
            with self.assertRaisesRegex(backup.BackupError, 'source_changed'):
                backup.capture(self.staging, self.source, self.now)
        self.assertFalse(any(backup.NAME.fullmatch(path.name) for path in self.staging.iterdir()))

    def test_restore_refuses_unsafe_members(self):
        blob = io.BytesIO()
        with tarfile.open(fileobj=blob, mode='w') as archive:
            archive.addfile(tarfile.TarInfo('content/../../another-directory'))
        blob.seek(0)
        with tarfile.open(fileobj=blob) as archive:
            with self.assertRaisesRegex(backup.BackupError, 'unsafe_archive_member'):
                backup.archive_inventory(archive)


if __name__ == '__main__':
    unittest.main()
