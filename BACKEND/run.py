from app.core.config import settings
import uvicorn
import importlib.util
import sys

if __name__ == "__main__":
    if not any(importlib.util.find_spec(module) for module in ("websockets", "wsproto")):
        print(f'WebSocket support is missing. Install it in this Python environment: "{sys.executable}" -m pip install "uvicorn[standard]"', flush=True)
        print("Live inspection will use HTTP polling until WebSocket support is installed and the backend restarted.", flush=True)
    uvicorn.run("app.main:app", host=settings.app_host, port=settings.app_port, reload=False)
