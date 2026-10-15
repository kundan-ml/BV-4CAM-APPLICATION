from pathlib import Path
from io import BytesIO
import asyncio
import tempfile
from PIL import Image
from fastapi import UploadFile
from app.api.routes import datasets, upload_folder
from app.core.config import settings
from app.utils.filename_parser import parse_inspection_filename
from unittest.mock import patch
from app.services.catalog import scan_dataset
from app.services.halcon_adapter import inspect_sample

class FakeDsmBridge:
    version="test-dsm-4cam"
    def inspect_lens(self,images):
        assert set(images)>={"h","d","n","p"}
        return {"status":"NOK","defects":[{"name":"Particle Inclusion","confidence":1.0}],"measurements":{"camera_count":4}}

def test_parser():
    name="IMG_Im0301_M20_C00220550-13_FBubble - Hole_U4_E4623_IOOSO_UmnU.h.bmp"
    base,ch,meta=parse_inspection_filename(name)
    assert ch=="h" and meta.defect_label=="Bubble - Hole"
    assert base.endswith("UmnU")

def test_multiple_class_tiff_layout():
    name="B00193_2024-12-03-151600_CV.4114_R_13_Position13_bits#4.tif"
    base,ch,_=parse_inspection_filename(name)
    assert ch=="p" and base.endswith("Position13_bits")
    with tempfile.TemporaryDirectory() as td:
        defect=Path(td)/"Real Defect"/"Particle Inclusion Folded Edge"
        defect.mkdir(parents=True)
        for camera in range(1,5):
            Image.new("L",(32,32),camera*30).save(defect/name.replace("#4",f"#{camera}"),"TIFF")
        with patch("app.services.catalog.save_manifest"):
            manifest=scan_dataset(Path(td),source_type="local-path",name="TIFF test")
        assert manifest.sample_count==1 and manifest.image_count==4
        sample=manifest.samples[0]
        assert set(sample.images)=={"h","d","n","p"}
        assert sample.position==1
        assert sample.metadata.defect_label=="Particle Inclusion Folded Edge"
        with patch("app.services.halcon_adapter.BRIDGE",FakeDsmBridge()):
            out=inspect_sample(sample)
        assert len(out)==4 and all(row.status=="NOK" for row in out)
        assert out[0].defects[0].name=="Particle Inclusion"

def test_setup_upload_does_not_create_inspection_tray():
    image=BytesIO()
    Image.new("L",(32,32),128).save(image,"BMP")
    payload=image.getvalue()
    names=[f"Lens.{channel}.bmp" for channel in ("h","d","n","p")]
    with tempfile.TemporaryDirectory() as directory, patch.object(settings,"storage_root",directory):
        def upload(name,purpose):
            files=[UploadFile(file=BytesIO(payload),filename=filename) for filename in names]
            return asyncio.run(upload_folder(files,names,name,purpose))
        setup=upload("Registration · Camera Head 1","setup")
        assert setup.source_type=="setup-upload" and setup.sample_count==1
        assert datasets()==[]
        inspection=upload("Inspection smoke","inspection")
        assert inspection.source_type=="upload" and inspection.sample_count==1
        assert [row["id"] for row in datasets()]==[inspection.id]

if __name__=="__main__":
    test_parser();test_multiple_class_tiff_layout();test_setup_upload_does_not_create_inspection_tray();print("backend v3 smoke: OK")
