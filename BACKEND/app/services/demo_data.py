from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

from app.core.config import settings
from app.services.catalog import list_manifests, scan_dataset

CATEGORIES = ["dark edge", "edge gap", "edge tear", "ehacm", "fov", "lncs"]
DEFECTS = ["Edge Defect", "Bubble - Hole", "Tear - Scratch", "Contact Lens Geometry"]


def _lens(path: Path, seed: int, dark: bool, defect: str):
    size = 640
    bg = 14 if dark else 34
    im = Image.new("L", (size, size), bg)
    d = ImageDraw.Draw(im)
    d.ellipse((72, 72, 568, 568), fill=205 if not dark else 115, outline=245, width=16)
    d.ellipse((105, 105, 535, 535), outline=30 if not dark else 215, width=5)
    d.ellipse((190, 190, 450, 450), outline=175 if not dark else 75, width=2)
    x = 125 + (seed * 61) % 360
    y = 130 + (seed * 83) % 350
    if "Edge" in defect:
        d.arc(
            (95, 95, 545, 545),
            start=(seed * 37) % 280,
            end=(seed * 37) % 280 + 34,
            fill=255,
            width=10,
        )
    elif "Bubble" in defect:
        d.ellipse((x, y, x + 35, y + 35), outline=250, width=8)
    elif "Scratch" in defect:
        d.line((x, y, min(x + 110, 540), min(y + 45, 540)), fill=250, width=7)
    else:
        d.ellipse((x, y, x + 18, y + 18), fill=245)
    im = im.filter(ImageFilter.GaussianBlur(radius=0.6))
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, "BMP")


def ensure_demo_dataset():
    existing = [m for m in list_manifests() if m.source_type == "demo"]
    if existing:
        return existing[0]
    root = settings.storage_path / "demo" / "sample_dataset"
    if not any(root.rglob("*.bmp")):
        idx = 1
        for c_i, cat in enumerate(CATEGORIES):
            for j in range(3):
                defect = DEFECTS[(c_i + j) % len(DEFECTS)]
                base = f"IMG_Im{idx:04d}_M{(idx % 28) + 1}_C0022{idx:04d}-{(j + 1):02d}_F{defect}_U{j % 7}_E{900 + idx}_IOOSO_UmnU"
                _lens(root / cat / f"{base}.h.bmp", idx, False, defect)
                if j != 2 or c_i % 2 == 0:
                    _lens(root / cat / f"{base}.d.bmp", idx, True, defect)
                idx += 1
    return scan_dataset(root, source_type="demo", name="Built-in Demo Dataset")
