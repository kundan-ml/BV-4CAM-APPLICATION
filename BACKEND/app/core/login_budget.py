"""Bounded in-process login attempt limiter; never trust forwarded client IPs."""

import threading
import time
from collections import OrderedDict, deque

from fastapi import HTTPException

from app.core.config import settings


class LoginBudget:
    def __init__(self):
        self._lock = threading.Lock()
        self._attempts: OrderedDict[tuple[str, str], deque[float]] = OrderedDict()

    def check(self, username: str, host: str):
        now = time.monotonic()
        with self._lock:
            buckets = []
            for key in (("host", host), ("user", username.strip().casefold()[:128])):
                bucket = self._attempts.setdefault(key, deque())
                self._attempts.move_to_end(key)
                while len(self._attempts) > 4096:
                    self._attempts.popitem(last=False)
                while bucket and bucket[0] <= now - 60:
                    bucket.popleft()
                if len(bucket) >= settings.login_attempts_per_minute:
                    raise HTTPException(
                        429,
                        "Too many login attempts; retry in one minute",
                        headers={"Retry-After": "60"},
                    )
                buckets.append(bucket)
            for bucket in buckets:
                bucket.append(now)
            while len(self._attempts) > 4096:
                self._attempts.popitem(last=False)


login_budget = LoginBudget()
