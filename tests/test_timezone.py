"""Tests for timezone awareness: config, helpers, scheduling, display and settings UI."""

from datetime import datetime, timezone as dt_timezone
from zoneinfo import ZoneInfo

import pytest

from app.extensions import db
from app.models import Event, Job, User
from app.utils.timezone import (
    get_user_timezone, is_valid_timezone, list_timezones, next_cron_run, to_local,
)


@pytest.fixture
def live_scheduler(app):
    """The scheduler is skipped in debug/test apps; install an unstarted in-memory one."""
    from apscheduler.schedulers.background import BackgroundScheduler
    from app.scheduler import scheduler
    saved = (scheduler.scheduler, scheduler.app)
    scheduler.app = app
    scheduler.scheduler = BackgroundScheduler(timezone='UTC')
    yield scheduler
    scheduler.scheduler, scheduler.app = saved


# ── Helpers ────────────────────────────────────────────────────────────────

class TestHelpers:

    def test_is_valid_timezone(self):
        assert is_valid_timezone('America/New_York')
        assert is_valid_timezone('UTC')
        assert not is_valid_timezone('Mars/Olympus_Mons')
        assert not is_valid_timezone('')
        assert not is_valid_timezone(None)

    def test_list_timezones_contains_common_zones(self):
        zones = list_timezones()
        assert 'UTC' in zones
        assert 'America/Chicago' in zones
        assert zones == sorted(zones)

    def test_to_local_treats_naive_as_utc(self, app):
        with app.app_context():
            local = to_local(datetime(2026, 7, 14, 12, 0), 'America/New_York')
            assert local.hour == 8  # EDT = UTC-4
            assert local.tzinfo.key == 'America/New_York'

    def test_to_local_converts_aware(self, app):
        with app.app_context():
            aware = datetime(2026, 1, 14, 12, 0, tzinfo=dt_timezone.utc)
            assert to_local(aware, 'America/New_York').hour == 7  # EST = UTC-5

    def test_next_cron_run_respects_timezone_and_dst(self, app):
        with app.app_context():
            # 07:00 New York in summer = 11:00 UTC; in winter = 12:00 UTC
            summer = next_cron_run('0 7 * * *', 'America/New_York',
                                   now=datetime(2026, 7, 14, 0, 0))
            winter = next_cron_run('0 7 * * *', 'America/New_York',
                                   now=datetime(2026, 1, 14, 0, 0))
            assert summer == datetime(2026, 7, 14, 11, 0)
            assert winter == datetime(2026, 1, 14, 12, 0)
            assert summer.tzinfo is None  # stored as naive UTC

    def test_next_cron_run_utc_default(self, app):
        with app.app_context():
            assert next_cron_run('0 7 * * *', None, now=datetime(2026, 7, 14, 0, 0)) \
                == datetime(2026, 7, 14, 7, 0)

    def test_user_preference_overrides_system(self, app, test_user):
        with app.app_context():
            user = db.session.get(User, test_user.id)
            assert get_user_timezone(user).key == 'UTC'
            user.timezone = 'Europe/Berlin'
            assert get_user_timezone(user).key == 'Europe/Berlin'
            user.timezone = 'Not/AZone'
            assert get_user_timezone(user).key == 'UTC'


# ── Config ─────────────────────────────────────────────────────────────────

class TestConfig:

    def test_invalid_timezone_falls_back_to_utc(self, app):
        from config import Config
        original = app.config['TIMEZONE']
        try:
            app.config['TIMEZONE'] = 'Bogus/Zone'
            Config.init_app(app)
            assert app.config['TIMEZONE'] == 'UTC'
        finally:
            app.config['TIMEZONE'] = original

    def test_system_timezone_from_config(self, app):
        from app.utils.timezone import get_system_timezone
        original = app.config['TIMEZONE']
        try:
            app.config['TIMEZONE'] = 'Asia/Tokyo'
            with app.app_context():
                assert get_system_timezone().key == 'Asia/Tokyo'
        finally:
            app.config['TIMEZONE'] = original


# ── Scheduler ──────────────────────────────────────────────────────────────

class TestSchedulerTimezone:

    def test_cron_trigger_uses_owner_timezone(self, app, test_job, live_scheduler):
        scheduler = live_scheduler
        with app.app_context():
            user = db.session.get(User, test_job.user_id)
            user.timezone = 'America/Los_Angeles'
            db.session.commit()

            assert scheduler.schedule_job(test_job.id, '0 7 * * *')
            ap_job = scheduler.scheduler.get_job(f'job_{test_job.id}')
            try:
                assert str(ap_job.trigger.timezone) == 'America/Los_Angeles'
                job = db.session.get(Job, test_job.id)
                # 07:00 Pacific is 14:00 or 15:00 UTC depending on DST
                assert job.next_scheduled_run.hour in (14, 15)
                assert job.next_scheduled_run.minute == 0
            finally:
                scheduler.scheduler.remove_job(f'job_{test_job.id}')

    def test_cron_trigger_uses_system_timezone_without_preference(self, app, test_job, live_scheduler):
        scheduler = live_scheduler
        original = app.config['TIMEZONE']
        try:
            app.config['TIMEZONE'] = 'Europe/Paris'
            with app.app_context():
                assert scheduler.schedule_job(test_job.id, '30 6 * * *')
                ap_job = scheduler.scheduler.get_job(f'job_{test_job.id}')
                assert str(ap_job.trigger.timezone) == 'Europe/Paris'
                scheduler.scheduler.remove_job(f'job_{test_job.id}')
        finally:
            app.config['TIMEZONE'] = original


# ── Display ────────────────────────────────────────────────────────────────

class TestDisplay:

    def test_localtime_filter(self, app, test_user):
        with app.test_request_context():
            from flask import render_template_string
            from flask_login import login_user
            user = db.session.get(User, test_user.id)
            user.timezone = 'Asia/Kolkata'  # UTC+5:30, no DST
            db.session.commit()
            login_user(user)
            out = render_template_string(
                "{{ dt|localtime('%H:%M %Z') }}|{{ display_timezone }}",
                dt=datetime(2026, 7, 14, 12, 0),
            )
            assert out == '17:30 IST|Asia/Kolkata'

    def test_localtime_filter_handles_none(self, app):
        with app.test_request_context():
            from flask import render_template_string
            assert render_template_string("[{{ dt|localtime }}]", dt=None) == '[]'

    def test_template_agent_datetimeformat_uses_owner_timezone(self, app, test_job):
        from app.agents.types.template_agent import TemplateAgent
        with app.app_context():
            user = db.session.get(User, test_job.user_id)
            user.timezone = 'America/New_York'
            db.session.commit()

            event = Event(agent_id=test_job.id, agent_type='test_agent',
                          user_id=test_job.user_id,
                          payload={'ts': '2026-07-14T13:00:00'}, metadata={})
            db.session.add(event)
            db.session.commit()

            agent = TemplateAgent(
                agent_id=test_job.id,
                config={'template': "{{ ts|datetimeformat('%-I:%M %p') }} / "
                                    "{{ ts|datetimeformat('%H:%M', 'UTC') }}",
                        'output_field': 'result', 'preserve_original': False},
                user_id=test_job.user_id,
            )
            result = agent.process([event])
            db.session.commit()
            assert result[0].payload['result'] == '9:00 AM / 13:00'


# ── Settings UI ────────────────────────────────────────────────────────────

class TestSettingsUI:

    def test_settings_page_shows_timezone_picker(self, auth_client):
        resp = auth_client.get('/auth/settings')
        assert resp.status_code == 200
        assert b'Timezone' in resp.data
        assert b'America/New_York' in resp.data
        assert b'System default (UTC)' in resp.data

    def test_update_timezone(self, app, auth_client, test_user):
        resp = auth_client.post('/auth/settings/timezone',
                                data={'tz-timezone': 'Europe/London'},
                                follow_redirects=True)
        assert resp.status_code == 200
        assert b'Timezone set to Europe/London' in resp.data
        with app.app_context():
            assert db.session.get(User, test_user.id).timezone == 'Europe/London'

    def test_reset_to_system_default(self, app, auth_client, test_user):
        auth_client.post('/auth/settings/timezone', data={'tz-timezone': 'Europe/London'})
        resp = auth_client.post('/auth/settings/timezone', data={'tz-timezone': ''},
                                follow_redirects=True)
        assert b'Timezone set to system default' in resp.data
        with app.app_context():
            assert db.session.get(User, test_user.id).timezone is None

    def test_rejects_invalid_timezone(self, app, auth_client, test_user):
        resp = auth_client.post('/auth/settings/timezone',
                                data={'tz-timezone': 'Nowhere/Land'},
                                follow_redirects=True)
        assert b'valid timezone' in resp.data
        with app.app_context():
            assert db.session.get(User, test_user.id).timezone is None

    def test_timezone_change_reschedules_agents(self, app, auth_client, test_job, live_scheduler):
        scheduler = live_scheduler
        with app.app_context():
            job = db.session.get(Job, test_job.id)
            job.schedule_cron = '0 9 * * *'
            job.schedule_enabled = True
            db.session.commit()
        try:
            resp = auth_client.post('/auth/settings/timezone',
                                    data={'tz-timezone': 'Australia/Sydney'},
                                    follow_redirects=True)
            assert b'1 scheduled agent(s) updated' in resp.data
            ap_job = scheduler.scheduler.get_job(f'job_{test_job.id}')
            assert str(ap_job.trigger.timezone) == 'Australia/Sydney'
        finally:
            if scheduler.scheduler.get_job(f'job_{test_job.id}'):
                scheduler.scheduler.remove_job(f'job_{test_job.id}')


# ── Database session timezone ──────────────────────────────────────────────

class TestDatabaseSessionTimezone:
    """func.now() defaults must agree with utcnow() whatever the server's timezone."""

    def test_session_timezone_is_utc(self, app):
        with app.app_context():
            assert db.session.execute(db.text('SHOW timezone')).scalar() == 'UTC'

    def test_server_default_now_matches_utcnow(self, app):
        from app.utils.timezone import utcnow
        with app.app_context():
            user = User(username='clockcheck', email='clock@example.com', password='password123')
            db.session.add(user)
            db.session.commit()
            assert abs((user.created_at - utcnow()).total_seconds()) < 300
