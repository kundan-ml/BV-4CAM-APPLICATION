"""Authenticated, additive history search and bounded CSV export."""

import sqlite3
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import ValidationError

from app.api.dependencies import _require
from app.core.config import settings
from app.core.data_operations import run_data_io
from app.models.inspection_history import HistoryFilters, HistoryPage
from app.services import inspection_history as history

router = APIRouter()


def history_filters(
    dataset_id: str | None = Query(default=None, max_length=128),
    status: Literal["OK", "NOK", "WARN"] | None = None,
    defect: str | None = Query(default=None, max_length=120),
    engine: str | None = Query(default=None, max_length=120),
    since: datetime | None = None,
    until: datetime | None = None,
    wt_index: int | None = Query(default=None, ge=1),
) -> HistoryFilters:
    try:
        return HistoryFilters(
            dataset_id=dataset_id,
            status=status,
            defect=defect,
            engine=engine,
            since=since,
            until=until,
            wt_index=wt_index,
        )
    except ValidationError as error:
        raise HTTPException(422, str(error)) from error


@router.get("/inspection-history", response_model=HistoryPage)
async def inspection_history(
    response: Response,
    filters: Annotated[HistoryFilters, Depends(history_filters)],
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=1000000),
):
    _require("Operator")
    response.headers["Cache-Control"] = "no-store"
    try:
        return await run_data_io(
            history.search_history, settings.storage_path, filters, limit, offset
        )
    except (history.HistoryLimitError, ValueError) as error:
        raise HTTPException(422, str(error)) from error
    except (OSError, sqlite3.Error) as error:
        raise HTTPException(
            503,
            "Inspection history is unavailable. Check the application data drive and logs.",
        ) from error


@router.get("/inspection-history/export")
async def export_inspection_history(
    filters: Annotated[HistoryFilters, Depends(history_filters)],
):
    _require("Operator")
    try:
        content = await run_data_io(
            history.export_history, settings.storage_path, filters
        )
    except (history.HistoryLimitError, ValueError) as error:
        raise HTTPException(422, str(error)) from error
    except (OSError, sqlite3.Error) as error:
        raise HTTPException(
            503,
            "Inspection history export is unavailable. Check the application data drive and logs.",
        ) from error
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="inspection-history.csv"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
