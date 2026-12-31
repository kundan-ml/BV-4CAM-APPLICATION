"""Fault-injection regressions; temporary storage, no HALCON, server or user data."""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from PIL import Image, UnidentifiedImageError

from app.core.config import settings
from app.models.schemas import (
    ChannelInspection, DefectPrediction, DatasetManifest, FilenameMetadata, ImageFilterSettings, ImageRecord,
    SampleInspection, SampleRecord, StorageRuntime, SystemSettings,
)


class StorageReliabilityTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="storage-reliability-test-")
        self.root = Path(self.temporary.name).resolve()
        self.stack = ExitStack()
        self.stack.enter_context(patch.object(settings, "storage_root", self.temporary.name))
        self.stack.enter_context(patch.object(settings, "halcon_bridge_lib", ""))
        # Services with module-level model loading are imported only after
        # selecting the disposable root and disabling native bridge loading.
        from app.services import storage_service, system_state
        self.storage = storage_service
        self.state = system_state
        self.stack.enter_context(patch.object(self.state, "SYSTEM_SETTINGS", SystemSettings()))
        self.stack.enter_context(patch.object(self.state, "STORAGE_RUNTIME", StorageRuntime()))
        self.stack.enter_context(patch.object(self.state, "IMAGE_FILTERS", ImageFilterSettings(
            storage_information="Reliability fixture", storage_path="optimization", image_count=100,
        )))
        self.spool = self.root / "optimization_pending"
        self.spool.mkdir()
        self.source = self.root / "original.tif"
        Image.new("L", (80, 40), 128).save(self.source)
        self.sample = SampleRecord(
            id="lens", position=1, wt_index=1, category="fixture", base_name="lens",
            metadata=FilenameMetadata(), images={"h": self.image("h", self.source)},
        )
        self.manifest = DatasetManifest(
            id="fixture", name="Fixture", source_type="upload", source_path=str(self.root),
            created_at=datetime.now(timezone.utc), sample_count=1, image_count=1,
            categories={}, channels={}, samples=[self.sample],
        )
        self.result = SampleInspection(
            dataset_id="fixture", sample_id="lens", position=1, wt_index=1,
            category="fixture", status="OK", channels=[], defects=[], created_at=datetime.now(timezone.utc),
        )

    def tearDown(self):
        self.stack.close()
        self.temporary.cleanup()

    @staticmethod
    def image(channel, source):
        return ImageRecord(channel=channel, filename=source.name, absolute_path=str(source), relative_path=source.name)

    def test_missing_staged_image_retains_pending_journal(self):
        entry = {"source": str(self.spool / "missing.bmp"), "destination": str(self.root / "output/missing.bmp")}
        self.state.STORAGE_RUNTIME.pending_images = [entry]
        self.state.save_model("storage_runtime.json", self.state.STORAGE_RUNTIME)
        before = (self.root / "storage_runtime.json").read_bytes()
        with self.assertRaisesRegex(OSError, "could not be transferred"):
            self.storage._flush_pending()
        self.assertEqual(self.state.STORAGE_RUNTIME.pending_images, [entry])
        self.assertEqual((self.root / "storage_runtime.json").read_bytes(), before)

    def test_valid_already_moved_image_is_verified_and_accepted(self):
        destination = self.root / "output/already-moved.bmp"
        destination.parent.mkdir()
        Image.new("L", (80, 40), 64).save(destination)
        before = destination.read_bytes()
        self.state.STORAGE_RUNTIME.pending_images = [{
            "source": str(self.spool / "already-moved.bmp"), "destination": str(destination),
        }]
        self.storage._flush_pending()
        self.assertEqual(self.state.STORAGE_RUNTIME.pending_images, [])
        self.assertEqual(destination.read_bytes(), before)

    def test_corrupt_already_moved_image_is_not_silently_accepted(self):
        destination = self.root / "corrupt-output.bmp"
        destination.write_bytes(b"not an image")
        entry = {"source": str(self.spool / "missing.bmp"), "destination": str(destination)}
        self.state.STORAGE_RUNTIME.pending_images = [entry]
        with self.assertRaises(OSError):
            self.storage._flush_pending()
        self.assertEqual(self.state.STORAGE_RUNTIME.pending_images, [entry])

    def test_second_corrupt_channel_rolls_back_only_own_staged_files(self):
        prior_source = self.spool / "previous-lens.bmp"
        Image.new("L", (8, 8), 32).save(prior_source)
        unrelated = self.spool / "untracked-keep.txt"
        unrelated.write_text("Do not remove other staging files")
        prior = {"source": str(prior_source), "destination": str(self.root / "output/previous-lens.bmp")}
        runtime = StorageRuntime(
            active=True, saved_lenses=7, saved_images=28, window_saved_lenses=7,
            position_counts={"1": 7}, error_counts={"old-defect": 2}, pending_images=[prior],
        )
        self.state.STORAGE_RUNTIME = runtime
        self.state.save_model("storage_runtime.json", runtime)
        counters_before = runtime.model_dump()
        bad = self.root / "corrupt-second-channel.tif"
        bad.write_bytes(b"corrupt TIFF fixture")
        self.sample.images["d"] = self.image("d", bad)
        original_bytes = self.source.read_bytes()
        previous_bytes = prior_source.read_bytes()
        journal_states = []
        save_model = self.state.save_model
        def capture_journal(name, model):
            if name == "storage_runtime.json":
                journal_states.append(model.model_dump(mode="json"))
            return save_model(name, model)
        with patch.object(self.storage.statistics_service, "record"), patch.object(self.state, "save_model", side_effect=capture_journal):
            with self.assertRaises(UnidentifiedImageError):
                self.storage.maybe_store(self.manifest, self.sample, self.result)
        self.assertTrue(any(len(value["pending_images"]) == 2 for value in journal_states), "First successful channel must be journaled before the second is decoded")
        self.assertEqual(runtime.model_dump(), counters_before)
        self.assertEqual(json.loads((self.root / "storage_runtime.json").read_text()), runtime.model_dump(mode="json"))
        self.assertEqual(set(path.name for path in self.spool.iterdir()), {prior_source.name, unrelated.name})
        self.assertEqual(prior_source.read_bytes(), previous_bytes)
        self.assertEqual(self.source.read_bytes(), original_bytes)
        self.assertEqual(bad.read_bytes(), b"corrupt TIFF fixture")

    def test_optional_statistics_failure_does_not_abort_image_storage(self):
        self.state.STORAGE_RUNTIME.active = True
        before = self.source.read_bytes()
        with patch.object(self.storage.statistics_service, "record", side_effect=OSError("statistics disk failure")), patch.object(self.state, "add_log") as warning:
            paths = self.storage.maybe_store(self.manifest, self.sample, self.result)
        self.assertEqual(len(paths), 1)
        self.assertEqual(self.state.STORAGE_RUNTIME.saved_lenses, 1)
        self.assertEqual(self.state.STORAGE_RUNTIME.pending_images, [])
        self.assertTrue(Path(paths[0]).is_file())
        self.assertEqual(self.source.read_bytes(), before)
        warning.assert_called_once()
        self.assertEqual(warning.call_args.args[0], "warning")
        self.assertIn("Optional inspection statistics", warning.call_args.args[1])

    def test_start_without_description_writes_before_target_is_reached(self):
        self.state.IMAGE_FILTERS.storage_information = ""
        self.storage.start()
        paths = self.storage.maybe_store(self.manifest, self.sample, self.result)
        self.assertTrue(self.state.STORAGE_RUNTIME.active)
        self.assertTrue(Path(paths[0]).is_file())
        self.assertEqual(self.state.STORAGE_RUNTIME.pending_images, [])

    def test_raw_bytes_and_all_illumination_annotated_output(self):
        defect=DefectPrediction(name="Bubble",confidence=1,channel="h",bbox_xywh_norm=[.25,.25,.5,.5])
        self.result.defects=[defect]
        self.result.channels=[ChannelInspection(channel="h",image_path=str(self.source),status="NOK",defects=[defect],engine="fixture",elapsed_ms=1)]
        self.sample.images["d"]=self.image("d",self.source)
        self.storage.start()
        paths=self.storage.maybe_store(self.manifest,self.sample,self.result)
        self.assertEqual(len(paths),2)
        self.assertEqual(self.state.STORAGE_RUNTIME.saved_images,2)
        for raw in map(Path,paths):
            self.assertEqual(raw.parent.name,"raw")
            self.assertEqual(raw.read_bytes(),self.source.read_bytes())
            base=raw.name[:-len(raw.suffix)]
            annotated=raw.parent.parent/"defects"/(base+".png")
            metadata=json.loads((annotated.with_suffix(".json")).read_text())
            self.assertEqual(metadata["overlay_scope"],"all-illuminations")
            self.assertEqual(len(metadata["overlay_defects"]),1)
            self.assertEqual(metadata["overlay_defects"][0]["channel"],"h")
            with Image.open(annotated) as image:
                self.assertEqual(image.size,(80,40))
                if metadata["channel"]=="h":
                    self.assertEqual(metadata["defects"][0]["name"],"Bubble")
                    self.assertNotEqual(image.getpixel((20,10)),(128,128,128))
                else:
                    self.assertEqual(metadata["defects"],[])
                    self.assertNotEqual(image.getpixel((20,10)),(128,128,128))
        self.assertEqual(self.state.STORAGE_RUNTIME.pending_images,[])

    def test_paired_saved_overlays_keep_raw_bytes_and_source_channel(self):
        defect = DefectPrediction(
            name="ML:Bubble",
            confidence=0.9,
            source_engine="ml",
            channel="p",
            bbox_xywh_norm=[0.25, 0.25, 0.5, 0.5],
        )
        self.result.defects = [defect]
        self.sample.images["p"] = self.image("p", self.source)
        self.storage.start()
        paths = self.storage.maybe_store(self.manifest, self.sample, self.result)
        self.assertEqual(len(paths), 2)
        for raw in map(Path, paths):
            self.assertEqual(raw.read_bytes(), self.source.read_bytes())
            annotated = raw.parent.parent / "defects" / (raw.stem + ".png")
            metadata = json.loads(annotated.with_suffix(".json").read_text())
            self.assertEqual(len(metadata["overlay_defects"]), 1)
            self.assertEqual(metadata["overlay_defects"][0]["channel"], "p")
            self.assertEqual(len(metadata["defects"]), int(metadata["channel"] == "p"))
            with Image.open(annotated) as image:
                self.assertEqual(image.getpixel((20, 10)), (255, 82, 82))

    def test_atomic_model_save_preserves_previous_json_when_replace_fails(self):
        original = SystemSettings(image_format="BMP")
        self.state.save_model("atomic-fixture.json", original)
        target = self.root / "atomic-fixture.json"
        before = target.read_bytes()
        with patch("app.persistence.files.os.replace", side_effect=OSError("replacement failed")):
            with self.assertRaisesRegex(OSError, "replacement failed"):
                self.state.save_model("atomic-fixture.json", SystemSettings(image_format="TIF"))
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(SystemSettings.model_validate_json(target.read_text()), original)
        self.assertEqual(list(self.root.glob(".atomic-fixture.json-*")), [])

    def test_maintenance_storage_error_still_runs_statistics_when_log_fails(self):
        # Importing the app builds its API object but does not enter lifespan or
        # start a server. Root/native settings remain isolated throughout.
        from app import main
        async def stop_after_one_iteration(_seconds):
            raise asyncio.CancelledError()
        with patch.object(main.storage_service, "tick", side_effect=OSError("storage unavailable")) as storage_tick, \
             patch.object(main.statistics_service, "tick") as statistics_tick, \
             patch.object(main, "add_log", side_effect=OSError("logs unavailable")), \
             patch.object(main.asyncio, "sleep", side_effect=stop_after_one_iteration), \
             patch.object(main.logging.getLogger(main.__name__), "warning") as fallback:
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(main.maintain_runtime())
        storage_tick.assert_called_once()
        statistics_tick.assert_called_once()
        fallback.assert_called_once()
        self.assertIn("Scheduled storage", fallback.call_args.args[0])


    def test_position_filter_and_individual_quotas(self):
        f=self.state.IMAGE_FILTERS
        f.positions=[1,2];f.storage_mode="per-position";f.image_count=1
        self.storage.start()
        self.assertEqual(len(self.storage._maybe_store(self.manifest,self.sample,self.result)),1)
        self.assertTrue(self.state.STORAGE_RUNTIME.active)
        self.assertEqual(self.storage._maybe_store(self.manifest,self.sample,self.result),[])
        excluded=self.sample.model_copy(update={"position":3})
        self.assertEqual(self.storage._maybe_store(self.manifest,excluded,self.result),[])
        second=self.sample.model_copy(update={"position":2,"id":"second"})
        result=self.result.model_copy(update={"position":2,"sample_id":"second"})
        saved=self.storage._maybe_store(self.manifest,second,result)
        self.assertEqual(len(saved),1)
        self.assertTrue(Path(saved[0]).is_file())
        self.assertFalse(self.state.STORAGE_RUNTIME.active)
        self.assertEqual(self.state.STORAGE_RUNTIME.position_counts,{"1":1,"2":1})

    def test_total_counts_lenses_not_camera_files(self):
        self.state.IMAGE_FILTERS.image_count=1
        sample=self.sample.model_copy(update={"images":{ch:self.image(ch,self.source) for ch in ("h","d","n","p")}})
        self.storage.start()
        saved=self.storage._maybe_store(self.manifest,sample,self.result)
        self.assertEqual(len(saved),4)
        self.assertTrue(all(Path(path).is_file() for path in saved))
        self.assertEqual(self.state.STORAGE_RUNTIME.saved_lenses,1)
        self.assertEqual(self.state.STORAGE_RUNTIME.saved_images,4)
        self.assertFalse(self.state.STORAGE_RUNTIME.active)

    def test_saving_enabled_schedule_does_not_arm_capture(self):
        from app.models.schemas import RecurringStorageSettings
        self.state.IMAGE_FILTERS.recurring=RecurringStorageSettings(enabled=True,start_date="2026-10-08",start_time="09:00")
        self.storage.tick(datetime(2026,10,8,10,0))
        self.assertFalse(self.state.STORAGE_RUNTIME.active)
        self.assertEqual(self.state.STORAGE_RUNTIME.schedule_key,"")

    def test_schedule_requires_arm_and_resets_quota_next_interval(self):
        from app.models.schemas import RecurringStorageSettings
        from app.services.storage_schedule import StorageSlot
        from datetime import timedelta
        f=self.state.IMAGE_FILTERS
        f.recurring=RecurringStorageSettings(enabled=True,start_date="2026-10-08",start_time="09:00",interval_enabled=True,interval_minutes=30)
        f.image_count=1
        anchor=datetime(2026,10,8,9,0)
        slot=StorageSlot(1,1,anchor,anchor+timedelta(minutes=30))
        with patch.object(self.storage,"current_slot",return_value=(slot,False)):
            self.storage.start()
            self.assertTrue(self.state.STORAGE_RUNTIME.active)
            self.storage._maybe_store(self.manifest,self.sample,self.result)
            self.assertFalse(self.state.STORAGE_RUNTIME.active)
            self.storage.tick(anchor+timedelta(minutes=10))
            self.assertFalse(self.state.STORAGE_RUNTIME.active)
        next_slot=StorageSlot(1,2,slot.end,slot.end+timedelta(minutes=30))
        with patch.object(self.storage,"current_slot",return_value=(next_slot,False)):
            self.storage.tick(next_slot.start)
            self.assertTrue(self.state.STORAGE_RUNTIME.active)
            self.assertEqual(self.state.STORAGE_RUNTIME.window_saved_lenses,0)
            self.assertEqual(self.state.STORAGE_RUNTIME.position_counts,{})

    def test_default_storage_path_has_no_duplicate_storage_directory(self):
        with patch("app.core.config.BACKEND_ROOT",self.root),patch.object(settings,"storage_root","./storage"):
            self.state.IMAGE_FILTERS.storage_path="./storage/optimization"
            self.assertEqual(self.storage._target_root(),self.root/"storage"/"optimization")

    def test_schedule_end_disarms_immediately(self):
        from app.models.schemas import RecurringStorageSettings
        self.state.IMAGE_FILTERS.recurring=RecurringStorageSettings(enabled=True,start_date="2026-10-08",start_time="09:00",end_mode="events",end_after_events=1)
        with patch.object(self.storage,"current_slot",return_value=(None,True)):
            self.storage.start()
        self.assertFalse(self.state.STORAGE_RUNTIME.active)
        self.assertEqual(self.state.STORAGE_RUNTIME.schedule_key,"")
        self.assertEqual(self.state.STORAGE_RUNTIME.reason,"recurring series completed")
        self.assertFalse(self.state.IMAGE_FILTERS.recurring.enabled)

    def test_per_error_uses_legend_keys_and_counts_lens_once_per_class(self):
        from app.models.schemas import DefectPrediction
        f=self.state.IMAGE_FILTERS
        f.error_classes=["surface"];f.storage_mode="per-error";f.image_count=1
        result=self.result.model_copy(update={"status":"NOK","defects":[DefectPrediction(name="Surface Imperfection",confidence=1),DefectPrediction(name="Surface Imperfection",confidence=1)]})
        with patch("app.recording.filters.get_status_legend",return_value={"defects":[{"key":"surface","match_terms":["surface imperfection"]}]}):
            self.storage.start()
            self.assertEqual(len(self.storage._maybe_store(self.manifest,self.sample,result)),1)
            self.assertEqual(self.state.STORAGE_RUNTIME.error_counts["surface"],1)
            self.assertFalse(self.state.STORAGE_RUNTIME.active)

if __name__ == "__main__":
    unittest.main()
