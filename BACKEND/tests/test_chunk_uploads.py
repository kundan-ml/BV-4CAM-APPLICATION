"""Isolated bounded upload tests: no HALCON, live jobs, or real history writes."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.core.config import settings
from app.api.chunk_uploads import CHUNK_BYTES, create_chunk_upload_router


class ChunkUploadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="chunk-upload-test-")
        self.storage = patch.object(settings, "storage_root", self.temp.name)
        self.storage.start()
        self.layout = patch("app.services.tray_layout.get_tray_layout", return_value={"images_per_tray": 16})
        self.layout.start()
        self.operator = patch("app.api.chunk_uploads._require")
        self.operator.start()
        app = FastAPI()
        app.include_router(create_chunk_upload_router(lambda root: root), prefix="/api/v1")
        self.client = TestClient(app)
        self.base = "/api/v1/datasets/uploads"

    def tearDown(self):
        self.client.close()
        self.layout.stop()
        self.operator.stop()
        self.storage.stop()
        self.temp.cleanup()

    def begin(self, count=1, size=3, **extra):
        response = self.client.post(self.base, json={"file_count": count, "total_bytes": size, **extra})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["upload_id"]

    def send(self, identifier, content=b"abc", index=0, path="Lot/lens.h.bmp", size=3, offset=0):
        return self.client.put(f"{self.base}/{identifier}/files/{index}",
            params={"path": path, "size": size, "offset": offset},
            content=content, headers={"content-type": "application/octet-stream"})

    def test_large_file_reconstructed_exactly_and_only_published_once(self):
        body = b"x" * CHUNK_BYTES + b"final image bytes"
        identifier = self.begin(size=len(body))
        from app.services.catalog import list_manifests
        self.assertEqual(list_manifests(), [])
        first = self.send(identifier, body[:CHUNK_BYTES], size=len(body))
        self.assertEqual(first.json(), {"next_offset": CHUNK_BYTES})
        self.assertEqual(list_manifests(), [])
        self.assertEqual(self.client.post(f"{self.base}/{identifier}/finish").status_code, 409)
        second = self.send(identifier, body[CHUNK_BYTES:], size=len(body), offset=CHUNK_BYTES)
        self.assertEqual(second.json(), {"next_offset": len(body)})
        finished = self.client.post(f"{self.base}/{identifier}/finish")
        self.assertEqual(finished.status_code, 200, finished.text)
        self.assertNotIn("samples", finished.json())
        self.assertEqual(len(list_manifests()), 1)
        self.assertEqual((Path(self.temp.name)/"uploads"/identifier/"Lot/lens.h.bmp").read_bytes(), body)
        again = self.client.post(f"{self.base}/{identifier}/finish")
        self.assertEqual(again.json()["id"], finished.json()["id"])
        self.assertEqual(len(list_manifests()), 1)
        # Lost finish acknowledgement must not cause cleanup to erase history.
        self.assertTrue(self.client.delete(f"{self.base}/{identifier}").json()["published"])
        self.assertEqual(len(list_manifests()), 1)

    def test_retry_identical_chunk_but_reject_conflicting_or_out_of_order(self):
        identifier = self.begin(size=6)
        self.assertEqual(self.send(identifier, size=6).json()["next_offset"], 3)
        self.assertEqual(self.send(identifier, size=6).json()["next_offset"], 3)
        self.assertEqual(self.send(identifier, b"xyz", size=6).status_code, 409)
        self.assertEqual(self.send(identifier, b"z", size=6, offset=4).status_code, 409)
        self.assertEqual(self.send(identifier, b"def", size=6, offset=3).status_code, 200)
        self.assertEqual(self.client.post(f"{self.base}/{identifier}/finish").status_code, 200)

    def test_setup_four_channels_preserves_names_and_sample_response(self):
        identifier = self.begin(count=4, size=12, purpose="setup", include_samples=True, name="Focus Check · Camera Head 1")
        for index, channel in enumerate(["h", "d", "n", "p"]):
            self.assertEqual(self.send(identifier, index=index, path=f"head/lens.{channel}.bmp").status_code, 200)
        result = self.client.post(f"{self.base}/{identifier}/finish").json()
        self.assertEqual(result["source_type"], "setup-upload")
        self.assertEqual(result["image_count"], 4)
        self.assertEqual(result["sample_count"], 1)
        self.assertEqual(set(result["samples"][0]["images"]), {"h", "d", "n", "p"})

    def test_path_and_duplicate_portable_path_validation(self):
        identifier = self.begin(count=2, size=6)
        for path in ["../x.h.bmp", "/x.h.bmp", "C:/x.h.bmp", "dir/../x.h.bmp", "dir//x.h.bmp", "CON.h.bmp", "x.h.jpg", "dir /x.h.bmp"]:
            self.assertEqual(self.send(identifier, path=path).status_code, 400, path)
        self.assertEqual(self.send(identifier).status_code, 200)
        self.assertEqual(self.send(identifier, index=1, path="lot/LENS.H.BMP").status_code, 400)
        self.assertEqual(self.send(identifier, index=1, path="Lot/lens.h.bmp/file.p.bmp").status_code, 400)

    def test_limits_empty_chunks_indices_and_sizes(self):
        identifier = self.begin()
        self.assertEqual(self.send(identifier, b"").status_code, 400)
        self.assertEqual(self.send(identifier, b"a"*(CHUNK_BYTES+1), size=CHUNK_BYTES+1).status_code, 413)
        self.assertEqual(self.send(identifier, index=1).status_code, 400)
        self.assertEqual(self.send(identifier, size=4).status_code, 400)
        self.assertEqual(self.client.post(self.base, json={"file_count": settings.max_upload_files+1, "total_bytes": 3}).status_code, 413)
        self.assertEqual(self.client.post(self.base, json={"file_count": 1, "total_bytes": settings.max_upload_mb*1024*1024+1}).status_code, 413)

    def test_abort_only_own_unpublished_stage_and_missing_session(self):
        identifier = self.begin()
        self.send(identifier)
        other = self.begin()
        self.assertEqual(self.client.delete(f"{self.base}/{identifier}").status_code, 200)
        self.assertFalse((Path(self.temp.name)/"uploads/.chunk-sessions"/identifier).exists())
        self.assertEqual(self.send(identifier).status_code, 404)
        self.assertEqual(self.send(other).status_code, 200)
        self.assertEqual(self.send("../../evil").status_code, 404)

    def test_finish_recovery_after_catalog_saved_before_session_ack(self):
        identifier = self.begin()
        self.send(identifier)
        finished = self.client.post(f"{self.base}/{identifier}/finish").json()
        import json
        state_path = Path(self.temp.name)/"uploads/.chunk-sessions"/identifier/"session.json"
        state = json.loads(state_path.read_text())
        state["dataset_id"] = None
        state_path.write_text(json.dumps(state))
        recovered = self.client.post(f"{self.base}/{identifier}/finish").json()
        self.assertEqual(recovered["id"], finished["id"])
        from app.services.catalog import list_manifests
        self.assertEqual(len(list_manifests()), 1)


if __name__ == "__main__":
    unittest.main()
