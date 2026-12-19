"""Single shared slowapi Limiter instance, so main.py and focus_router.py
rate-limit against the same state instead of each owning its own."""

from slowapi import Limiter
from slowapi.util import get_remote_address

limiter = Limiter(key_func=get_remote_address)
