import importlib.util
import sys

import uvicorn
from app.core.config import settings

if __name__ == "__main__":
    if not any(
        importlib.util.find_spec(module) for module in ("websockets", "wsproto")
    ):
        print(
            f'WebSocket support is missing. Install it in this Python environment: "{sys.executable}" -m pip install "uvicorn[standard]"',
            flush=True,
        )
        print(
            "Live inspection will use HTTP polling until WebSocket support is installed and the backend restarted.",
            flush=True,
        )
    # Station coordination/model ownership is process-local. Do not inherit a
    # deployment host's WEB_CONCURRENCY and start independent inspection queues.
    uvicorn.run(
        "app.main:app",
        host=settings.app_host,
        port=settings.app_port,
        reload=False,
        workers=1,
    )
