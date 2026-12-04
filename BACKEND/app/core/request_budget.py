"""ASGI admission/body budgets before multipart parsing or GPU/file ownership."""

import asyncio
import tempfile
from pathlib import Path

from fastapi import HTTPException
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import settings
from app.core.http_session import public_mutation, request_token, validate_origin
from app.core.roles import has_role
from app.core.storage_budget import ensure_storage_space
from app.core.workers import WorkLane, run_worker
from app.services.auth_sessions import session_user


class RequestBudgetMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app
        self.active = 0
        self.viewers = 0
        self.large_imports = 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] == "websocket":
            if self.viewers >= settings.max_websocket_connections:
                return await send(
                    {
                        "type": "websocket.close",
                        "code": 1013,
                        "reason": "Station viewer capacity reached",
                    }
                )
            self.viewers += 1
            try:
                return await self.app(scope, receive, send)
            finally:
                self.viewers -= 1
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        if self.active >= settings.max_http_requests:
            return await JSONResponse(
                {"detail": "Station request capacity reached; retry shortly"},
                status_code=503,
                headers={"Retry-After": "1"},
            )(scope, receive, send)
        self.active += 1
        started = False
        received = 0
        space_checked_at = -16 * 1024 * 1024
        owns_import = False
        path = scope.get("path", "")
        lens_upload = path.endswith(("/inspect/frame", "/setup/focus/import-snapshot"))
        dataset_upload = path.endswith(
            ("/datasets/upload-folder", "/datasets/upload-zip")
        )
        backup_validation = path == "/api/v1/maintenance/backup/validate"
        large_import = lens_upload or dataset_upload or backup_validation
        if lens_upload:
            maximum = settings.max_frame_mb * 1024 * 1024 + 65536
        elif dataset_upload:
            maximum = (
                settings.max_upload_mb * 1024 * 1024 + settings.max_upload_files * 8192
            )
        elif backup_validation:
            # Exact metadata-backup route only; retain the normal 2 MiB budget
            # for other configuration endpoints. Additional space is multipart
            # envelope overhead, not a larger allowed ZIP file.
            maximum = 128 * 1024 * 1024 + 65536
        else:
            maximum = 2 * 1024 * 1024

        async def limited_receive() -> Message:
            nonlocal received, space_checked_at
            try:
                message = await asyncio.wait_for(
                    receive(), settings.request_body_timeout_s
                )
            except TimeoutError as error:
                raise HTTPException(408, "Request body timed out") from error
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > maximum:
                    raise HTTPException(413, "Request body exceeds station limit")
                if large_import and received - space_checked_at >= 16 * 1024 * 1024:
                    # Multipart parsers may spool before the endpoint executes.
                    # Guard both the app storage drive and the OS spool drive.
                    await run_worker(
                        WorkLane.IO,
                        ensure_storage_space,
                        settings.storage_path,
                        16 * 1024 * 1024,
                    )
                    await run_worker(
                        WorkLane.IO,
                        ensure_storage_space,
                        Path(tempfile.gettempdir()),
                        16 * 1024 * 1024,
                    )
                    space_checked_at = received
            return message

        async def observed_send(message: Message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            headers = dict(scope.get("headers", []))
            length = headers.get(b"content-length")
            if length is not None:
                if not length.isdigit():
                    raise HTTPException(400, "Invalid Content-Length")
                if int(length) > maximum:
                    raise HTTPException(413, "Request body exceeds station limit")
            if path.startswith("/api/v1/") and scope.get("method") not in {
                "GET",
                "HEAD",
                "OPTIONS",
            }:
                request = HTTPConnection(scope)
                validate_origin(request)
                if not public_mutation(path):
                    user = await run_worker(
                        WorkLane.AUTH, session_user, request_token(request)
                    )
                    scope.setdefault("state", {})["bv4cam_verified_user"] = user
                    if not user.logged_in or not has_role(user.role, "Operator"):
                        raise HTTPException(403, "Sign in to perform this action")
                    if path.rstrip("/") in {
                        "/api/v1/maintenance/backup",
                        "/api/v1/maintenance/backup/validate",
                    } and not has_role(user.role, "Administrator"):
                        raise HTTPException(403, "Administrator permission required")
            if large_import:
                if self.large_imports >= settings.max_concurrent_imports:
                    raise HTTPException(
                        429, "Concurrent upload capacity reached; retry shortly"
                    )
                self.large_imports += 1
                owns_import = True
            await self.app(scope, limited_receive, observed_send)
        except HTTPException as error:
            if started:
                raise
            await JSONResponse({"detail": error.detail}, status_code=error.status_code)(
                scope, receive, send
            )
        finally:
            if owns_import:
                self.large_imports -= 1
            self.active -= 1
