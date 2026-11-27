"""
Timezone helpers.

Storage convention: every datetime Muninn writes to the database is *naive UTC*
(``datetime.utcnow()`` / ``func.now()`` on a UTC database).  Timezones are only
applied at the edges:

* **Scheduling** – cron expressions are interpreted in the agent owner's
  timezone, so ``0 7 * * *`` means 07:00 local time, DST included.
* **Display** – timestamps are converted to the viewer's timezone when rendered.

The effective timezone is resolved as: user preference → ``TIMEZONE`` env var /
app config → UTC.
"""

import logging
from datetime import datetime, timezone as dt_timezone
from functools import lru_cache
from typing import Optional, Union
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

logger = logging.getLogger(__name__)

DEFAULT_TIMEZONE = 'UTC'

TzLike = Union[str, ZoneInfo, None]


def is_valid_timezone(name: Optional[str]) -> bool:
    """Return True if ``name`` is a valid IANA timezone identifier."""
    if not name or not isinstance(name, str):
        return False
    try:
        ZoneInfo(name)
        return True
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return False


@lru_cache(maxsize=None)
def _zone(name: str) -> ZoneInfo:
    return ZoneInfo(name)


@lru_cache(maxsize=1)
def list_timezones() -> list:
    """Sorted list of IANA timezone names suitable for a picker."""
    names = {
        n for n in available_timezones()
        if '/' in n and not n.startswith(('Etc/', 'SystemV/', 'posix/', 'right/'))
    }
    names.add('UTC')
    return sorted(names)


def resolve_timezone(tz: TzLike) -> ZoneInfo:
    """Turn a name / ZoneInfo / None into a ZoneInfo, falling back to the system default."""
    if isinstance(tz, ZoneInfo):
        return tz
    if tz and is_valid_timezone(tz):
        return _zone(tz)
    return get_system_timezone()


def get_system_timezone() -> ZoneInfo:
    """The instance-wide default timezone (``TIMEZONE`` in config / .env)."""
    name = DEFAULT_TIMEZONE
    try:
        from flask import current_app
        name = current_app.config.get('TIMEZONE') or DEFAULT_TIMEZONE
    except RuntimeError:
        # Outside an app context – read the config module directly.
        try:
            from config import Config
            name = Config.TIMEZONE
        except Exception:
            pass
    if not is_valid_timezone(name):
        return _zone(DEFAULT_TIMEZONE)
    return _zone(name)


def get_user_timezone(user) -> ZoneInfo:
    """Timezone for a User object (or None): their preference, else the system default."""
    pref = getattr(user, 'timezone', None) if user is not None else None
    if pref and is_valid_timezone(pref):
        return _zone(pref)
    return get_system_timezone()


def get_user_timezone_by_id(user_id: Optional[int]) -> ZoneInfo:
    """Timezone for a user ID; tolerant of missing users / no app context."""
    if user_id is None:
        return get_system_timezone()
    try:
        from app.extensions import db
        from app.models import User
        return get_user_timezone(db.session.get(User, user_id))
    except Exception:
        return get_system_timezone()


def get_display_timezone() -> ZoneInfo:
    """Timezone for the current request's viewer."""
    try:
        from flask_login import current_user
        if current_user and getattr(current_user, 'is_authenticated', False):
            return get_user_timezone(current_user)
    except Exception:
        pass
    return get_system_timezone()


def utcnow() -> datetime:
    """Current time as *naive* UTC – Muninn's storage convention.

    Drop-in replacement for ``datetime.utcnow()``, which is deprecated since
    Python 3.12.
    """
    return datetime.now(dt_timezone.utc).replace(tzinfo=None)


def to_local(dt: Optional[datetime], tz: TzLike = None) -> Optional[datetime]:
    """Convert a datetime to an aware datetime in ``tz``.

    Naive datetimes are assumed to be UTC (Muninn's storage convention).
    """
    if dt is None:
        return None
    target = resolve_timezone(tz) if tz is not None else get_display_timezone()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=dt_timezone.utc)
    return dt.astimezone(target)


def utc_naive(dt: datetime) -> datetime:
    """Convert any datetime to naive UTC (naive input is assumed to already be UTC)."""
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(dt_timezone.utc).replace(tzinfo=None)


def next_cron_run(cron_expression: str, tz: TzLike = None,
                  now: Optional[datetime] = None) -> datetime:
    """Next fire time of ``cron_expression`` evaluated in ``tz``, returned as naive UTC."""
    from croniter import croniter
    zone = resolve_timezone(tz)
    base = now or datetime.now(dt_timezone.utc)
    if base.tzinfo is None:
        base = base.replace(tzinfo=dt_timezone.utc)
    nxt = croniter(cron_expression, base.astimezone(zone)).get_next(datetime)
    return utc_naive(nxt)
