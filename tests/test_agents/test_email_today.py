"""today() in email agent templates."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.agents.types import email_agent
from app.agents.types.email_agent import EmailAgent


class _Stub:
    user_id = 7

    def log(self, *args, **kwargs):
        pass


@pytest.fixture(autouse=True)
def frozen(monkeypatch):
    # 02:00 UTC on Dec 26 is still Dec 25 in Los Angeles.
    monkeypatch.setattr(email_agent, 'utcnow', lambda: datetime(2026, 12, 26, 2, 0))
    monkeypatch.setattr(
        email_agent, 'get_user_timezone_by_id',
        lambda user_id: ZoneInfo('America/New_York' if user_id == 7 else 'UTC'))


@pytest.mark.parametrize('template, payload, expected', [
    ('The weather for {{ today(timezone) }} in Los Angeles',
     {'timezone': 'America/Los_Angeles'},
     'The weather for Friday, December 25 in Los Angeles'),
    ('{{ today("UTC") }}', {}, 'Saturday, December 26'),
    # No, missing or invalid timezone: the agent owner's timezone.
    ('{{ today() }}', {}, 'Friday, December 25'),
    ('{{ today(timezone) }}', {}, 'Friday, December 25'),
    ('{{ today("Not/AZone") }}', {}, 'Friday, December 25'),
    ('{{ today(fmt="%Y-%m-%d") }}', {}, '2026-12-25'),
    # An existing payload field called "today" still wins.
    ('{{ today }}', {'today': 'from payload'}, 'from payload'),
])
def test_today(template, payload, expected):
    assert EmailAgent._render_template(_Stub(), template, payload) == expected
