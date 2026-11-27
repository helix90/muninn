"""
Server-wide pause switch for scheduled execution.

The web server and CLI commands are separate processes with separate
APScheduler instances, so `flask scheduler-stop` cannot reach the server's
scheduler directly. Instead the pause state lives in the database and the
server checks it right before every scheduled run (and health sweep).
Manual runs from the UI are not affected.
"""

import logging
from typing import Optional

from app.extensions import db
from app.utils.timezone import utcnow

logger = logging.getLogger(__name__)

PAUSE_KEY = 'scheduler.paused'


def get_pause_state() -> Optional[dict]:
    """Return {'since': iso, 'source': str} while paused, else None.

    Fails open (not paused) if the setting can't be read, e.g. before
    migration 019 has run, so a missing table never stops scheduling.
    """
    from app.models import AppSetting
    try:
        row = db.session.get(AppSetting, PAUSE_KEY)
    except Exception as e:
        try:
            db.session.rollback()
        except Exception:
            pass
        logger.warning(f"Could not read scheduler pause state, assuming running: {e}")
        return None
    if row is None or not row.value or not row.value.get('paused'):
        return None
    return row.value


def is_paused() -> bool:
    return get_pause_state() is not None


def set_paused(paused: bool, source: str = 'cli') -> None:
    """Pause or resume scheduled execution for every process sharing this database."""
    from app.models import AppSetting
    row = db.session.get(AppSetting, PAUSE_KEY)
    if paused:
        value = {'paused': True, 'since': utcnow().isoformat(timespec='seconds') + 'Z',
                 'source': source}
        if row is None:
            db.session.add(AppSetting(key=PAUSE_KEY, value=value))
        else:
            row.value = value
    elif row is not None:
        db.session.delete(row)
    db.session.commit()
    logger.info(f"Scheduled execution {'paused' if paused else 'resumed'} (source: {source})")
