"""Temporary-storage regressions; never call HALCON or machine hardware."""
from __future__ import annotations
import csv
import json
import os
import tempfile
import unittest
import zipfile
from contextlib import ExitStack
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch
from PIL import Image
from pydantic import ValidationError
from app.core.config import settings
from app.models.schemas import (DatasetManifest, DefectPrediction, FilenameMetadata, FocusConfig,
    ImageFilterSettings, ImageRecord, MetricLimit, RecurringStorageSettings, SampleInspection,
    SampleRecord, StorageRuntime, SystemSettings)
from app.services.storage_schedule import current_slot
from app.services.focus_checks import evaluate, validate_config
from app.services.bv_scripts import validate_requested_script


class ManualRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory(prefix="manual-runtime-test-")
        self.root=Path(self.temporary.name)
        self.stack=ExitStack()
        self.stack.enter_context(patch.object(settings,"storage_root",self.temporary.name))
        from app.services import system_state,storage_service,statistics_service,registration_service
        self.state=system_state;self.storage=storage_service;self.stats=statistics_service;self.registration=registration_service
        self.stack.enter_context(patch.object(self.state,"SYSTEM_SETTINGS",SystemSettings()))
        self.stack.enter_context(patch.object(self.state,"STORAGE_RUNTIME",StorageRuntime()))
        self.stack.enter_context(patch.object(self.state,"IMAGE_FILTERS",ImageFilterSettings(storage_information="Test reason",storage_path="optimization",image_count=2)))
        self.source=self.root/"original.tif";Image.new("L",(80,40),128).save(self.source)
        self.sample=SampleRecord(id="lens",position=1,wt_index=1,category="test",base_name="lens",metadata=FilenameMetadata(),images={"h":ImageRecord(channel="h",filename=self.source.name,absolute_path=str(self.source),relative_path=self.source.name)})
        self.manifest=DatasetManifest(id="test",name="Fixture",source_type="upload",source_path=str(self.root),created_at=datetime.now(timezone.utc),sample_count=1,image_count=1,categories={},channels={},samples=[self.sample])

    def tearDown(self):
        self.stack.close();self.temporary.cleanup()

    def result(self,status="OK",defects=None):
        return SampleInspection(dataset_id="test",sample_id="lens",position=1,wt_index=1,category="test",status=status,channels=[],defects=defects or [],created_at=datetime.now(timezone.utc))

    def recurring(self,**values):
        return RecurringStorageSettings(**{"enabled":True,"start_date":"2026-10-05","start_time":"08:00",**values})

    def test_daily_intervals_are_anchored_not_restart_relative(self):
        config=self.recurring(every_n=2,interval_enabled=True,interval_minutes=60)
        self.assertEqual(current_slot(config,datetime(2026,10,5,7,59)),(None,False))
        slot,ended=current_slot(config,datetime(2026,10,5,10,30))
        self.assertFalse(ended);self.assertEqual((slot.event,slot.interval),(1,3))
        self.assertEqual(slot.start,datetime(2026,10,5,10))
        self.assertEqual(current_slot(config,datetime(2026,10,6,10)),(None,False))
        slot,_=current_slot(config,datetime(2026,10,7,8,1));self.assertEqual((slot.event,slot.interval),(2,1))

    def test_weekly_calendar_and_end_conditions(self):
        config=self.recurring(pattern="weekly",every_n=2,weekdays=[0,2],end_mode="events",end_after_events=3)
        slot,_=current_slot(config,datetime(2026,10,7,9));self.assertEqual(slot.event,2)
        self.assertEqual(current_slot(config,datetime(2026,10,12,9)),(None,False))
        slot,_=current_slot(config,datetime(2026,10,19,9));self.assertEqual(slot.event,3)
        self.assertEqual(current_slot(config,datetime(2026,10,20,8)),(None,True))
        end=self.recurring(end_mode="date",end_date="2026-10-09")
        self.assertEqual(current_slot(end,datetime(2026,10,9,8)),(None,True))
        for values in ({"start_date":"bad"},{"pattern":"weekly","weekdays":[]},{"weekdays":[8]},{"end_mode":"date","end_date":"2026-10-01"}):
            with self.subTest(values=values),self.assertRaises(ValidationError):self.recurring(**values)

    def test_real_bmp_and_tiff_subject_preserve_original_bytes(self):
        before=self.source.read_bytes()
        bmp=self.storage._save_image(self.source,self.root/"output",{"storage_information":"Test subject"})
        self.assertEqual(bmp.read_bytes()[:2],b"BM")
        with Image.open(bmp) as image:self.assertEqual(image.size,(80,40))
        self.state.SYSTEM_SETTINGS.image_format="TIF"
        target=self.storage._save_image(self.source,self.root/"output-tiff",{"storage_information":"Test subject","sample_id":"lens"})
        with Image.open(target) as image:
            self.assertEqual(json.loads(image.tag_v2[270])["sample_id"],"lens")
            self.assertEqual(bytes(image.tag_v2[40095]).decode("utf-16le").rstrip("\0"),"Test subject")
        self.assertEqual(self.source.read_bytes(),before)

    def test_staging_flushes_each_lens_and_quota_clears_reason(self):
        self.storage.start()
        first=self.storage.maybe_store(self.manifest,self.sample,self.result())
        self.assertEqual(len(first),1);self.assertTrue(Path(first[0]).exists())
        self.assertEqual(self.state.STORAGE_RUNTIME.pending_images,[])
        second=self.storage.maybe_store(self.manifest,self.sample,self.result())
        self.assertFalse(self.state.STORAGE_RUNTIME.active)
        self.assertTrue(all(Path(path).exists() for path in first+second))
        self.assertEqual(self.state.STORAGE_RUNTIME.pending_images,[])
        self.assertEqual(self.state.IMAGE_FILTERS.storage_information,"")
        self.assertTrue(self.source.exists())

    def test_scheduled_quota_does_not_restart_same_window_and_can_be_stopped(self):
        self.state.IMAGE_FILTERS.recurring=self.recurring(interval_enabled=True,interval_minutes=60)
        self.storage.start()  # Saving an enabled schedule no longer arms it.
        self.storage.tick(datetime(2026,10,5,8,30));runtime=self.state.STORAGE_RUNTIME
        self.assertTrue(runtime.active);self.assertEqual(runtime.interval_index,1)
        runtime.count_complete=True;runtime.active=False
        self.storage.tick(datetime(2026,10,5,8,45));self.assertFalse(runtime.active)
        self.storage.tick(datetime(2026,10,5,9,5));self.assertTrue(runtime.active);self.assertEqual(runtime.interval_index,2)
        self.state.IMAGE_FILTERS.recurring.enabled=False
        self.storage.tick(datetime(2026,10,5,9,10));self.assertFalse(runtime.active);self.assertEqual(runtime.schedule_key,"")
        self.state.IMAGE_FILTERS.storage_information="reason";self.state.IMAGE_FILTERS.recurring=self.recurring()
        self.storage.start()
        self.storage.tick(datetime(2026,10,5,7));self.assertFalse(runtime.active);self.assertTrue(runtime.schedule_key)
        self.storage.stop();self.assertFalse(self.state.IMAGE_FILTERS.recurring.enabled)

    def test_storage_invalid_inputs_rejected_before_start(self):
        self.state.IMAGE_FILTERS.storage_path="C:/Production"
        with self.assertRaisesRegex(ValueError,"C:"):self.storage.start()
        self.state.IMAGE_FILTERS.storage_path="optimization";self.state.IMAGE_FILTERS.storage_information=" "
        self.storage.start()
        self.assertTrue(self.state.STORAGE_RUNTIME.active)

    def test_statistics_deduplicate_export_interval_and_safe_retention(self):
        result=self.result("NOK",[DefectPrediction(name="Surface Imperfection",confidence=1)])
        # Windows clocks can return the same timestamp for successive calls.
        # Model a distinct inspection explicitly, not by relying on clock speed.
        next_result=self.result().model_copy(update={"created_at":result.created_at+timedelta(microseconds=1)})
        self.stats.record(result);self.stats.record(result);self.stats.record(next_result)
        counts=self.stats.snapshot();self.assertEqual(counts["total"],2);self.assertEqual(counts["defects"]["Surface Imperfection"],1)
        now=datetime.now(timezone.utc);self.state.SYSTEM_SETTINGS.csv_retention_minutes=1
        directory=self.root/"statistics";directory.mkdir()
        user=directory/"operator.csv";user.write_text("keep")
        owned=directory/"inspection_stats_20000101_000000_000000.csv";owned.write_text("old")
        for path in (user,owned):os.utime(path,(now.timestamp()-120,now.timestamp()-120))
        self.stats.tick(now);exports=list(directory.glob("inspection_stats_*.csv"))
        self.assertEqual(len(exports),1);self.assertTrue(user.exists());self.assertFalse(owned.exists())
        with exports[0].open(encoding="utf-8-sig") as source:row=next(csv.DictReader(source))
        self.assertEqual(float(row["yield_percent"]),50)
        self.stats.tick(now+timedelta(seconds=10));self.assertEqual(len(list(directory.glob("inspection_stats_*.csv"))),1)
        self.state.SYSTEM_SETTINGS.csv_memory_enabled=False
        self.stats.tick(now+timedelta(days=1));self.assertTrue(exports[0].exists())

    def test_log_weekday_rotation_reads_legacy_and_new(self):
        log=self.root/"logs";log.mkdir()
        (log/"system.jsonl").write_text(json.dumps({"time":"2000-01-01T00:00:00Z","level":"info","message":"legacy"})+"\ninvalid\n")
        self.state.add_log("info","current")
        self.assertEqual([row["message"] for row in self.state.get_logs(2)],["legacy","current"])
        self.assertEqual(len(list(log.glob("*-W*/*.txt"))),1)

    def test_invalid_existing_settings_are_never_overwritten_on_load(self):
        path=self.root/"invalid.json";path.write_text('{"plc_port":-1}')
        before=path.read_bytes()
        with self.assertWarns(RuntimeWarning):loaded=self.state._load_model("invalid.json",SystemSettings,SystemSettings())
        self.assertEqual(loaded.plc_port,801);self.assertEqual(path.read_bytes(),before)

    def test_focus_measures_image_but_never_invents_jig_geometry(self):
        config=FocusConfig()
        general=evaluate(str(self.source),"h","general",config)
        self.assertEqual(general["metrics"][0]["value"],128)
        lens=evaluate(str(self.source),"h","lens",config)
        geometry=next(item for item in lens["metrics"] if item["key"]=="outer_circle_diameter")
        self.assertIsNone(geometry["value"]);self.assertEqual(geometry["status"],"unavailable")
        self.assertNotIn("outer_ring_roundness",[item["key"] for item in lens["metrics"]])
        hidden=evaluate(str(self.source),"h","lens",config,include_hidden=True)
        self.assertIn("outer_ring_roundness",[item["key"] for item in hidden["metrics"]])
        override=config.limits[0].model_copy(update={"enabled":False})
        config.channel_limits={"h":[override]}
        self.assertNotIn("brightness",[item["key"] for item in evaluate(str(self.source),"h","general",config)["metrics"]])
        config.limits[0].optimum_min=999
        with self.assertRaises(ValueError):validate_config(config)

    def test_per_head_registration_archives_are_bounded_and_estimate_labeled(self):
        self.registration.run_registration(self.manifest,self.sample,1)
        self.registration.run_registration(self.manifest,self.sample,2)
        self.assertEqual(self.registration.current(1)["camera_head"],1)
        self.assertEqual(self.registration.current(2)["calibration_status"],"offline-estimate")
        self.assertIn("Unverified",self.registration.current(2)["note"])
        self.registration.save_outbox(1)
        self.assertTrue((self.root/"Outbox/Machine/Head1/Registration.json").exists())
        for _ in range(8):self.registration.direct_inbox(1)
        self.assertEqual(len(list((self.root/"Inbox/Machine/RegistrationArchive/Head1").glob("*.zip"))),5)
        self.assertEqual(self.registration.inbox_registration(1)["camera_head"],1)
        self.assertFalse((self.root/"Inbox/Machine/Head2/Registration.json").exists())

    def test_only_real_exported_dsm_script_is_accepted(self):
        validate_requested_script(None,"AUTO");validate_requested_script("DSM_BV.hdev","DSM BV")
        for script,lens in (("SPH.hdev","SPH"),(None,"TOR"),("unrelated.hdev","AUTO")):
            with self.assertRaises(ValueError):validate_requested_script(script,lens)

    def test_data_package_contains_real_values_metadata_originals_and_pdf(self):
        from app.services.report_service import make_data_package
        archive=make_data_package(self.manifest,self.sample,2)
        with zipfile.ZipFile(archive) as bundle:
            self.assertIsNone(bundle.testzip())
            self.assertEqual(bundle.read("images/h/original.tif"),self.source.read_bytes())
            self.assertTrue(bundle.read("report.pdf").startswith(b"%PDF"))
            camera=json.loads(bundle.read("camera_parameters.json"))
            self.assertEqual(camera["camera_head"],2);self.assertFalse(camera["native_pfs_available"])
            rows=list(csv.DictReader(bundle.read("values.csv").decode("utf-8-sig").splitlines()))
            self.assertIn("halo_concentricity",[row["key"] for row in rows])
            geometry=next(row for row in rows if row["key"]=="outer_circle_diameter")
            self.assertEqual(geometry["value"],"n/a");self.assertEqual(geometry["status"],"unavailable")
        report=make_data_package(self.manifest,self.sample,2,report_only=True)
        self.assertTrue(report.read_bytes().startswith(b"%PDF"))
        qa_target=os.environ.get("MANUAL_REPORT_QA_PATH")
        if qa_target:
            import shutil
            shutil.copy2(report,qa_target)


if __name__=="__main__":unittest.main()
