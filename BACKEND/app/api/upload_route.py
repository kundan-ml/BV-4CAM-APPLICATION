from collections.abc import Awaitable, Callable

from fastapi import HTTPException, Request, Response
from fastapi.routing import APIRoute

from app.api.dependencies import _require
from app.core.config import settings


class FolderUploadRoute(APIRoute):
    """Parse large camera folders before FastAPI applies its 1,000-part default.

    Keep this override local to folder uploads. The existing multipart API,
    validation, file-size limit, and OpenAPI schema remain unchanged.
    """

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def upload_handler(request: Request) -> Response:
            _require("Operator")
            # Allow bounded multipart overhead in addition to the image limit.
            max_request_bytes = (
                settings.max_upload_mb * 1024 * 1024 + settings.max_upload_files * 8192
            )
            content_length = request.headers.get("content-length")
            if (
                content_length
                and content_length.isdigit()
                and int(content_length) > max_request_bytes
            ):
                raise HTTPException(413, "Upload too large")
            async with request.form(
                max_files=settings.max_upload_files,
                max_fields=settings.max_upload_files
                + 2,  # relative_paths, name, purpose
                max_part_size=8192,
            ):
                # FastAPI reuses the parsed form on this same Request instance.
                return await handler(request)

        return upload_handler
