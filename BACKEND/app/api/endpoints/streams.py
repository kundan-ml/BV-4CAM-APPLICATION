"""Streams HTTP endpoints; public URLs and schemas are unchanged."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.core.data_operations import run_data_io
from app.services.jobs import LIVE_SUBSCRIBERS, SUBSCRIBERS, get_job, live_snapshot

router = APIRouter()


@router.websocket("/ws/jobs/{job_id}")
async def job_socket(ws: WebSocket, job_id: str):
    await ws.accept()
    record = await run_data_io(get_job, job_id)
    if record is None:
        await ws.send_json({"type": "failed", "error": "Unknown job"})
        await ws.close(code=1008)
        return
    q: asyncio.Queue = asyncio.Queue(maxsize=200)
    SUBSCRIBERS[job_id].add(q)
    try:
        await ws.send_json({"type": "snapshot", "job": record.model_dump(mode="json")})
        if record.status in {"completed", "failed", "cancelled"}:
            return
        while True:
            payload = await q.get()
            await ws.send_json(payload)
            if payload.get("type") in {"completed", "failed", "cancelled"}:
                break
    except WebSocketDisconnect:
        pass
    finally:
        SUBSCRIBERS[job_id].discard(q)
        if not SUBSCRIBERS[job_id]:
            SUBSCRIBERS.pop(job_id, None)


@router.websocket("/ws/inspection")
async def inspection_socket(ws: WebSocket):
    """Read-only system stream; viewers never start, cancel, or own jobs."""
    await ws.accept()
    queue: asyncio.Queue = asyncio.Queue(maxsize=200)
    LIVE_SUBSCRIBERS.add(queue)
    # Register before taking the snapshot. Events queued while send_json
    # yields are delivered afterwards, and duplicate older events are skipped.
    initial = live_snapshot()
    last_sequence = initial["sequence"]
    receive_task = asyncio.create_task(ws.receive())
    event_task = asyncio.create_task(queue.get())
    try:
        await ws.send_json(initial)
        while True:
            done, _ = await asyncio.wait(
                {receive_task, event_task},
                timeout=20,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if receive_task in done:
                message = receive_task.result()
                if message["type"] == "websocket.disconnect":
                    break
                # Reading disconnects even while idle avoids leaking viewer
                # queues until the next lens is inspected.
                receive_task = asyncio.create_task(ws.receive())
            if event_task in done:
                payload = event_task.result()
                if payload.get("type") == "resync":
                    payload = live_snapshot()
                if payload["sequence"] > last_sequence:
                    await ws.send_json(payload)
                    last_sequence = payload["sequence"]
                event_task = asyncio.create_task(queue.get())
            elif not done:
                await ws.send_json(
                    {
                        "type": "heartbeat",
                        "stream_id": initial["stream_id"],
                        "sequence": last_sequence,
                    }
                )
    except (WebSocketDisconnect, RuntimeError, asyncio.CancelledError):
        pass
    finally:
        LIVE_SUBSCRIBERS.discard(queue)
        receive_task.cancel()
        event_task.cancel()
        try:
            await asyncio.gather(receive_task, event_task, return_exceptions=True)
        except asyncio.CancelledError:
            pass
