"""flask scheduler-stop / scheduler-start: a DB-backed, cross-process pause switch."""

from unittest.mock import Mock, patch

import pytest

from app.extensions import db
from app.services import scheduler_control


@pytest.fixture
def scheduler_app(app, restore_scheduler, monkeypatch):
    """Point the global scheduler at the test app with no jitter and a mock agent service."""
    scheduler = restore_scheduler
    scheduler.app = app
    scheduler.agent_service = Mock()
    scheduler.agent_service.run_agent.return_value = {'success': True, 'events_created': 0}
    monkeypatch.setitem(app.config, 'SCHEDULER_JITTER_MIN_SECONDS', 0)
    monkeypatch.setitem(app.config, 'SCHEDULER_JITTER_MAX_SECONDS', 0)
    return scheduler


class TestPauseState:

    def test_round_trip(self, app):
        with app.app_context():
            assert scheduler_control.get_pause_state() is None
            scheduler_control.set_paused(True, source='test')
            state = scheduler_control.get_pause_state()
            assert state['source'] == 'test' and state['since'].endswith('Z')
            assert scheduler_control.is_paused()
            scheduler_control.set_paused(False)
            assert not scheduler_control.is_paused()

    def test_resume_when_not_paused_is_noop(self, app):
        with app.app_context():
            scheduler_control.set_paused(False)
            assert not scheduler_control.is_paused()

    def test_fails_open_when_unreadable(self, app):
        with app.app_context(), patch.object(db.session, 'get', side_effect=RuntimeError('no table')):
            assert scheduler_control.get_pause_state() is None


class TestExecutionHonoursPause:

    @patch('app.scheduler.scheduler._rate_limiter')
    def test_scheduled_run_skipped_while_paused(self, _limiter, app, test_job, scheduler_app):
        from app.scheduler.scheduler import execute_scheduled_job
        with app.app_context():
            scheduler_control.set_paused(True)
        execute_scheduled_job(test_job.id)
        scheduler_app.agent_service.run_agent.assert_not_called()

    @patch('app.scheduler.scheduler._rate_limiter')
    def test_scheduled_run_proceeds_when_resumed(self, _limiter, app, test_job, scheduler_app):
        from app.scheduler.scheduler import execute_scheduled_job
        with app.app_context():
            scheduler_control.set_paused(True)
            scheduler_control.set_paused(False)
        execute_scheduled_job(test_job.id)
        scheduler_app.agent_service.run_agent.assert_called_once()

    def test_health_sweep_skipped_while_paused(self, app, scheduler_app):
        from app.scheduler.scheduler import execute_health_sweep
        with app.app_context():
            scheduler_control.set_paused(True)
        with patch('app.services.health_service.sweep_all_agents') as sweep:
            execute_health_sweep()
            sweep.assert_not_called()

    def test_health_sweep_runs_when_active(self, app, scheduler_app):
        from app.scheduler.scheduler import execute_health_sweep
        with patch('app.services.health_service.sweep_all_agents', return_value=0) as sweep:
            execute_health_sweep()
            sweep.assert_called_once()


class TestCliCommands:

    def test_stop_status_start(self, app, runner):
        out = runner.invoke(args=['scheduler-stop'])
        assert out.exit_code == 0 and 'paused' in out.output.lower()
        with app.app_context():
            assert scheduler_control.is_paused()

        assert 'already paused' in runner.invoke(args=['scheduler-stop']).output
        assert 'PAUSED since' in runner.invoke(args=['scheduler-status']).output

        out = runner.invoke(args=['scheduler-start'])
        assert out.exit_code == 0 and 'resumed' in out.output
        with app.app_context():
            assert not scheduler_control.is_paused()
        assert 'already running' in runner.invoke(args=['scheduler-start']).output
        assert 'Scheduled execution: active' in runner.invoke(args=['scheduler-status']).output


class TestDashboard:

    def test_dashboard_shows_paused(self, app, auth_client):
        with app.app_context():
            scheduler_control.set_paused(True)
        resp = auth_client.get('/scheduler/')
        assert resp.status_code == 200
        assert b'Paused' in resp.data and b'flask scheduler-start' in resp.data
