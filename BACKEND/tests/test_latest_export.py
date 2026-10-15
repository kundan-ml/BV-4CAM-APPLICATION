import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import export_portable


class LatestExportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        patcher = patch.object(export_portable, 'ROOT', self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        files = ['LensInspection.exe', 'data/ui-preferences.json',
                 'data/config/tray-layout.json', 'data/config/status-symbol-legend.json',
                 'data/halcon/lens_halcon_dsm_bridge.dll',
                 'data/halcon/algorithms/DSM_BV.hdev', 'data/halcon/algorithms/DSM_BV.hdpl',
                 'data/halcon/licenses/lisance.dat']
        for name in files:
            file = self.root / 'RELEASE' / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text('fixture')
        (self.root / 'RELEASE/data/config.json').write_text('{}')
        templates = self.root / 'BACKEND/packaging/windows'
        templates.mkdir(parents=True)
        for name in ('TRANSFER_README.md', 'Test-Inspection.ps1'):
            (templates / name).write_text('fixture')
        self.output = self.root / 'EXPORT'
        self.output.mkdir()

    def test_rebuild_keeps_only_latest_and_archives_existing_data_and_license(self):
        (self.output / 'old.txt').write_text('preserve old export')
        latest = export_portable.export(self.output, latest_only=True)
        history = latest / 'Application/data/storage/history.json'
        history.parent.mkdir()
        history.write_text('preserve user history')
        export_portable.export(self.output, latest_only=True)
        self.assertEqual([p.name for p in self.output.iterdir()], ['Latest'])
        self.assertEqual((latest / 'Application/data/halcon/licenses/lisance.dat').read_text(), 'fixture')
        self.assertFalse((latest / 'Source').exists())
        backups = self.root / '.build-cache/export-archive'
        self.assertEqual(len(list(backups.rglob('old.txt'))), 1)
        self.assertEqual(len(list(backups.rglob('history.json'))), 1)
        manifest = json.loads((latest / 'TRANSFER_MANIFEST.json').read_text())
        self.assertIn('Application/data/halcon/licenses/lisance.dat', [f['path'] for f in manifest['files']])

    def test_failed_export_preserves_existing_export(self):
        old = self.output / 'keep.txt'
        old.write_text('keep')
        (self.root / 'RELEASE/data/halcon/algorithms/DSM_BV.hdpl').unlink()
        with self.assertRaises(FileNotFoundError):
            export_portable.export(self.output, latest_only=True)
        self.assertEqual(old.read_text(), 'keep')

    def test_latest_cleanup_cannot_target_another_folder(self):
        with self.assertRaisesRegex(ValueError, 'limited'):
            export_portable.export(self.root / 'other', latest_only=True)


if __name__ == '__main__':
    unittest.main()
