"""Raw image encoding and real defect overlays, without quota/state writes."""

from __future__ import annotations

import json
import math
import uuid
from collections.abc import Collection
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, TiffImagePlugin

from app.engines.ml_config import PAIRED_ILLUMINATIONS
from app.models.inspection import DefectPrediction
from app.services import system_state as state


def defects_for_illumination(
    defects: list[DefectPrediction],
    channel: str,
    *,
    available_channels: Collection[str] = (),
) -> list[DefectPrediction]:
    # Older results can lack overlay metadata. Share a detector's box only
    # when both views of the same lens are present in this save request.
    show_pair = channel in PAIRED_ILLUMINATIONS and all(
        view in available_channels for view in PAIRED_ILLUMINATIONS
    )
    return [
        d
        for d in defects
        if d.source_engine != "ml"
        or not d.channel
        or d.channel == channel
        or channel in (d.overlay_channels or ())
        or (show_pair and d.channel in PAIRED_ILLUMINATIONS and d.bbox_xywh_norm)
    ]


def _encode_image(src: Path, dst: Path, metadata: dict):
    fmt = state.SYSTEM_SETTINGS.image_format
    if fmt == "BMP":
        with Image.open(src) as im:
            if im.mode.startswith("I;16") or im.mode == "I":
                im = im.convert("I").point(lambda value: value / 256).convert("L")
            elif im.mode not in {"1", "L", "P", "RGB"}:
                im = im.convert("RGB")
            im.save(dst, "BMP")
        return dst
    with Image.open(src) as im:
        info = TiffImagePlugin.ImageFileDirectory_v2()
        if hasattr(im, "tag_v2"):
            for tag in (270, 315, 33432, 40091, 40092, 40093, 40094, 40095):
                if tag in im.tag_v2:
                    info[tag] = im.tag_v2[tag]
        previous = info.get(270)
        try:
            source_metadata = json.loads(previous) if isinstance(previous, str) else {}
        except ValueError:
            source_metadata = {"source_description": previous}
        info[270] = json.dumps(
            {
                **(source_metadata if isinstance(source_metadata, dict) else {}),
                **metadata,
            },
            ensure_ascii=False,
        )
        info[40095] = (metadata.get("storage_information", "") + "\0").encode(
            "utf-16le"
        )
        info.tagtype[40095] = 1
        im.save(dst, "TIFF", tiffinfo=info)
    return dst


def _save_image(src: Path, dst_base: Path, metadata: dict):
    dst = dst_base.with_suffix(
        ".bmp" if state.SYSTEM_SETTINGS.image_format == "BMP" else ".tif"
    )
    temporary = dst.with_name(f".{dst.name}.{uuid.uuid4().hex}.tmp")
    try:
        _encode_image(src, temporary, metadata)
        temporary.replace(dst)
    finally:
        temporary.unlink(missing_ok=True)
    return dst


def _save_annotated(
    src: Path,
    dst: Path,
    defects: list[DefectPrediction],
    *,
    bounding_boxes_only: bool = False,
):
    """Render predictions using the original file format for classwise copies."""
    with Image.open(src) as source:
        image = (
            source.convert("I").point(lambda value: value / 256).convert("RGB")
            if source.mode.startswith("I;16") or source.mode == "I"
            else source.convert("RGB")
        )
        draw = ImageDraw.Draw(image)
        width, height = image.size
        stroke = max(2, round(min(width, height) / 500))
        font = ImageFont.load_default(size=max(12, round(min(width, height) / 70)))
        missing = []

        def point(x: float, y: float):
            return (
                max(0, min(width - 1, round(x * width))),
                max(0, min(height - 1, round(y * height))),
            )

        for defect in defects:
            color = "#ff5252"
            if defect.overlay_color:
                try:
                    Image.new("RGB", (1, 1), defect.overlay_color)
                    color = defect.overlay_color
                except ValueError:
                    pass
            polygon = defect.polygon_norm
            box = defect.bbox_xywh_norm
            anchor = None
            points = []
            if (
                polygon
                and len(polygon) >= 3
                and all(
                    len(p) == 2 and all(math.isfinite(v) for v in p) for p in polygon
                )
            ):
                points = [point(*p) for p in polygon]
                if not bounding_boxes_only:
                    draw.line(points + [points[0]], fill=color, width=stroke)
                    anchor = min(points, key=lambda p: (p[1], p[0]))
            if (
                box
                and len(box) == 4
                and all(math.isfinite(v) for v in box)
                and box[2] > 0
                and box[3] > 0
            ):
                x, y, w, h = box
                left, top = point(x, y)
                right, bottom = point(x + w, y + h)
                draw.rectangle((left, top, right, bottom), outline=color, width=stroke)
                anchor = (left, top)
            elif bounding_boxes_only and points:
                xs, ys = zip(*points)
                left, top = min(xs), min(ys)
                draw.rectangle(
                    (left, top, max(xs), max(ys)), outline=color, width=stroke
                )
                anchor = (left, top)
            if anchor:
                label = defect.name
                bounds = draw.textbbox((0, 0), label, font=font)
                draw.text(
                    (
                        min(anchor[0], max(0, width - (bounds[2] - bounds[0]) - 4)),
                        max(0, anchor[1] - (bounds[3] - bounds[1]) - 8),
                    ),
                    label,
                    font=font,
                    fill=color,
                    stroke_width=1,
                )
            else:
                missing.append(defect.name)
        # Never invent locations for HALCON results without geometry.
        if missing and not bounding_boxes_only:
            draw.text(
                (8, 8),
                "No geometry: " + ", ".join(dict.fromkeys(missing)),
                font=font,
                fill="#ffb454",
            )
        # Lossless fast encoding: much less CPU than PNG's default level 6.
        # Raw frames remain byte-identical; only overlay file size changes.
        if bounding_boxes_only:
            image.save(dst, source.format)
        else:
            image.save(dst, "PNG", compress_level=1)
    return dst
