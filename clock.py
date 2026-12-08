"""Time in one place, so tests can control it."""
import time as _time
from datetime import datetime
from .config import TZ


def now():
    return datetime.now(TZ)


def sleep(seconds):
    if seconds > 0:
        _time.sleep(seconds)


def sleep_until(when):
    while True:
        left = (when - now()).total_seconds()
        if left <= 0:
            return
        sleep(min(left, 30))


def fmt(dt):
    """Wed 9 Dec, 7:00 PM"""
    h = dt.strftime("%I").lstrip("0")
    return f"{dt.strftime('%a')} {dt.day} {dt.strftime('%b')}, {h}:{dt.strftime('%M %p')}"


def fmt_time(dt):
    return f"{dt.strftime('%I').lstrip('0')}:{dt.strftime('%M %p')}"


def fmt_day(dt):
    return f"{dt.strftime('%a')} {dt.day} {dt.strftime('%b')}"
