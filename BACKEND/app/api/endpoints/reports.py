"""Reports HTTP endpoints; public URLs and schemas are unchanged."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse

from app.api.dependencies import _manifest, _sample
from app.models.reports import DataPackageRequest
from app.services.report_service import make_data_package

router = APIRouter()


@router.post("/setup/data-package")
def data_package(
    req: DataPackageRequest, report: Literal["zip", "pdf"] = Query(default="zip")
):
    m = _manifest(req.dataset_id)
    s = (
        _sample(m, req.sample_id)
        if req.sample_id
        else (m.samples[0] if m.samples else None)
    )
    try:
        p = make_data_package(m, s, req.camera_head, report_only=report == "pdf")
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return FileResponse(
        p,
        media_type="application/pdf" if report == "pdf" else "application/zip",
        filename=p.name,
    )
