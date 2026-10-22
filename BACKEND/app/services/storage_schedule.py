"""Pure local-server-time recurrence calculation (no camera or filesystem effects)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from app.models.storage import RecurringStorageSettings


@dataclass(frozen=True)
class StorageSlot:
    event: int
    interval: int
    start: datetime
    end: datetime


def current_slot(
    config: RecurringStorageSettings, now: datetime
) -> tuple[StorageSlot | None, bool]:
    """Return active anchored event/interval and whether the series has ended.

    Missing past events are not replayed. Counts reflect the configured anchor,
    not backend restart time. Callers pass local naive server time.
    """
    if not config.enabled:
        return None, False
    anchor = datetime.fromisoformat(f"{config.start_date}T{config.start_time}")
    if now < anchor:
        return None, False
    if config.end_mode == "date":
        end = datetime.fromisoformat(f"{config.end_date}T{config.start_time}")
        if now >= end:
            return None, True
    if config.pattern == "daily":
        days = (now - anchor).days
        event = days // config.every_n + 1
        start = anchor + timedelta(days=(event - 1) * config.every_n)
    else:
        weekdays = sorted(set(config.weekdays))
        monday = anchor.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(
            days=anchor.weekday()
        )
        clock = timedelta(
            hours=anchor.hour, minutes=anchor.minute, seconds=anchor.second
        )
        week = (now - monday).days // 7
        block = week // config.every_n
        first_count = sum(day >= anchor.weekday() for day in weekdays)
        candidates = []
        for candidate_block in (block, block - 1):
            if candidate_block < 0:
                continue
            for index, day in enumerate(weekdays):
                candidate = (
                    monday
                    + timedelta(weeks=candidate_block * config.every_n, days=day)
                    + clock
                )
                if anchor <= candidate <= now:
                    event = (
                        sum(d >= anchor.weekday() and d <= day for d in weekdays)
                        if candidate_block == 0
                        else first_count
                        + (candidate_block - 1) * len(weekdays)
                        + index
                        + 1
                    )
                    candidates.append((candidate, event))
        if not candidates:
            return None, False
        start, event = max(candidates)
    if config.end_mode == "events" and (
        event > config.end_after_events
        or event == config.end_after_events
        and now >= start + timedelta(days=1)
    ):
        return None, True
    if now >= start + timedelta(days=1):
        return None, False
    interval = (
        int((now - start).total_seconds() // (config.interval_minutes * 60))
        if config.interval_enabled
        else 0
    )
    interval_start = (
        start + timedelta(minutes=interval * config.interval_minutes)
        if config.interval_enabled
        else start
    )
    end = (
        min(
            start + timedelta(days=1),
            interval_start + timedelta(minutes=config.interval_minutes),
        )
        if config.interval_enabled
        else start + timedelta(days=1)
    )
    return StorageSlot(event, interval + 1, interval_start, end), False
