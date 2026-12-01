from __future__ import annotations

import csv
import json
import tempfile
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from app.models.datasets import DatasetManifest, SampleRecord
from app.services import system_state as state
from app.services.focus_checks import TAB_KEYS, evaluate, validate_config
from app.services.output_storage import output_folder
from app.services.registration_service import current as current_registration


def _report(
    path: Path,
    manifest: DatasetManifest,
    sample: SampleRecord | None,
    camera_head: int,
    rows: list[dict],
) -> None:
    styles = getSampleStyleSheet()
    small = styles["BodyText"]
    small.fontSize = 8
    small.leading = 11
    story = [
        Paragraph("Focus and hardware-jig checks", styles["Title"]),
        Paragraph(
            f"Camera head {camera_head} | {escape(manifest.name)}", styles["Heading2"]
        ),
        Paragraph(
            f"Generated {datetime.now(timezone.utc).isoformat()} | User {escape(state.current_session().username)}",
            small,
        ),
        Paragraph(f"Sample: {escape(sample.base_name if sample else 'n/a')}", small),
        Spacer(1, 12),
        Paragraph(
            "Measured offline: image brightness, contrast and sharpness. Calibrated HALCON jig geometry and native camera PFS are not connected; unavailable values are n/a, never simulated. This report includes all configured checks regardless of the current user's display role.",
            small,
        ),
        Spacer(1, 12),
    ]
    cells = [["Channel / test", "Metric", "Value", "Status", "Optimum / acceptable"]]
    for row in rows:
        cells.append(
            [
                Paragraph(escape(f"{row['channel']} / {row['tab']}"), small),
                Paragraph(escape(row["label"]), small),
                str(row["value"] if row["value"] is not None else "n/a"),
                Paragraph(escape(row["status"]), small),
                Paragraph(
                    escape(
                        f"{row['optimum_min']} - {row['optimum_max']} / {row['acceptable_min']} - {row['acceptable_max']}"
                    ),
                    small,
                ),
            ]
        )
    table = Table(cells, colWidths=[92, 126, 46, 62, 177], repeatRows=1, hAlign="LEFT")
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#253448")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                (
                    "ROWBACKGROUNDS",
                    (0, 1),
                    (-1, -1),
                    [colors.white, colors.HexColor("#f2f5f8")],
                ),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                ("TOPPADDING", (0, 0), (-1, -1), 7),
                ("LINEBELOW", (0, 0), (-1, 0), 0.6, colors.HexColor("#7194bd")),
            ]
        )
    )
    story.append(table)
    SimpleDocTemplate(
        str(path),
        pagesize=A4,
        leftMargin=46,
        rightMargin=46,
        topMargin=40,
        bottomMargin=40,
        title="Focus and hardware-jig checks",
    ).build(story)


def make_data_package(
    manifest: DatasetManifest,
    sample: SampleRecord | None,
    camera_head: int = 1,
    report_only: bool = False,
) -> Path:
    if not 1 <= camera_head <= 64:
        raise ValueError("Camera head must be between 1 and 64")
    validate_config(state.FOCUS_CONFIG)
    root = output_folder("Focus Reports", "data_packages")
    root.mkdir(parents=True, exist_ok=True)
    stamp = f"{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')}_{uuid.uuid4().hex[:8]}"
    target = (
        root / f"camera_head_{camera_head}_{stamp}.{'pdf' if report_only else 'zip'}"
    )
    rows = []
    if sample:
        for channel in ("h", "d", "n", "p"):
            record = sample.images.get(channel)
            if not record:
                continue
            for tab in TAB_KEYS:
                output = evaluate(
                    record.absolute_path,
                    channel,
                    tab,
                    state.FOCUS_CONFIG,
                    include_hidden=True,
                )
                for metric in output["metrics"]:
                    rows.append(
                        {
                            "camera_head": camera_head,
                            "channel": channel,
                            "tab": tab,
                            "key": metric["key"],
                            "label": metric["label"],
                            "value": metric["value"],
                            "status": metric["status"],
                            "optimum_min": metric["optimum"][0],
                            "optimum_max": metric["optimum"][1],
                            "acceptable_min": metric["acceptable"][0],
                            "acceptable_max": metric["acceptable"][1],
                            "reason": metric["reason"] or "",
                            "filename": record.filename,
                            "position": sample.position,
                        }
                    )
    with tempfile.TemporaryDirectory(prefix="focus-package-", dir=root) as directory:
        temporary = Path(directory)
        pdf = temporary / "report.pdf"
        _report(pdf, manifest, sample, camera_head, rows)
        if report_only:
            import shutil

            shutil.copy2(pdf, target)
        else:
            columns = [
                "camera_head",
                "channel",
                "tab",
                "key",
                "label",
                "value",
                "status",
                "optimum_min",
                "optimum_max",
                "acceptable_min",
                "acceptable_max",
                "reason",
                "filename",
                "position",
            ]
            with (temporary / "values.csv").open(
                "w", newline="", encoding="utf-8-sig"
            ) as output:
                writer = csv.DictWriter(output, fieldnames=columns)
                writer.writeheader()
                writer.writerows(
                    {
                        **row,
                        "value": row["value"] if row["value"] is not None else "n/a",
                    }
                    for row in rows
                )
            cameras = [
                camera.model_dump()
                for camera in state.CAMERA_SYSTEM.cameras
                if camera.head == camera_head
            ]
            payloads = {
                "camera_parameters.json": {
                    "camera_head": camera_head,
                    "cameras": cameras,
                    "native_pfs_available": False,
                },
                "lighting.json": {
                    "camera_head": camera_head,
                    "cameras": [
                        {
                            key: camera[key]
                            for key in (
                                "channel",
                                "pulse_width_us",
                                "current_a",
                                "led_channel",
                            )
                        }
                        for camera in cameras
                    ],
                },
                "registration.json": current_registration(camera_head),
                "focus_configuration.json": state.FOCUS_CONFIG.model_dump(),
            }
            for filename, payload in payloads.items():
                (temporary / filename).write_text(
                    json.dumps(payload, indent=2), encoding="utf-8"
                )
            (temporary / "README.txt").write_text(
                "Offline focus checks. JSON camera parameters are NOT native camera PFS files. Registration may be an unverified compatibility estimate and is not applied to DSM. See each value's reason in values.csv; unavailable geometric results are n/a. All configured results are included irrespective of UI role.\n",
                encoding="utf-8",
            )
            with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as bundle:
                for path in temporary.iterdir():
                    bundle.write(path, path.name)
                if sample:
                    for channel, record in sample.images.items():
                        bundle.write(
                            record.absolute_path,
                            f"images/{channel}/{Path(record.filename).name}",
                        )
    state.add_log(
        "info",
        f"Offline focus data package created for head {camera_head}: {target.name}",
    )
    return target
