import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from app.core.config import settings
from app.services.local_folders import list_local_folders
from app.services.catalog import scan_dataset

class LocalFoldersTests(unittest.TestCase):
    def test_listing_and_direct_loading_do_not_copy_images(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory).resolve();source=root/'source';source.mkdir();(source/'Camera').mkdir()
            image=source/'Frame_Position1.h.bmp';image.write_bytes(b'original')
            with patch.object(settings,'storage_root',str(root/'storage')),patch.object(settings,'allow_arbitrary_local_paths',True),patch.object(settings,'app_host','127.0.0.1'):
                listing=list_local_folders(str(source))
                self.assertEqual([entry['name'] for entry in listing['folders']],['Camera'])
                manifest=scan_dataset(source,source_type='local-path')
                self.assertEqual(Path(next(iter(manifest.samples[0].images.values())).absolute_path),image)
                self.assertFalse((root/'storage'/'uploads').exists())
                self.assertEqual(image.read_bytes(),b'original')
    def test_disabled_and_missing_paths(self):
        with patch.object(settings,'allow_arbitrary_local_paths',False):
            with self.assertRaises(PermissionError):list_local_folders()
        with tempfile.TemporaryDirectory() as directory,patch.object(settings,'allow_arbitrary_local_paths',True),patch.object(settings,'app_host','127.0.0.1'):
            with self.assertRaises(FileNotFoundError):list_local_folders(str(Path(directory)/'missing'))
