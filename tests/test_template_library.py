"""Tests for the Template Library (Feature 10)."""

import json
from datetime import timedelta
from email import message_from_string
from email.header import decode_header, make_header
from unittest.mock import MagicMock, patch

import feedparser
import pytest
from app.agents.registry import agent_registry
from app.agents.types.telegram_agent import TelegramAgent
from app.extensions import db
from app.models import DataStore, DelayedEvent, Event, Job
from app.scenarios.export_import import import_scenario
from app.services.agent_service import AgentService
from app.services.credential_service import CredentialService
from app.template_library import catalog
from app.utils.timezone import utcnow


class TestCatalog:
    def test_returns_list(self):
        templates = catalog.get_all()
        assert isinstance(templates, list)

    def test_all_templates_loaded(self):
        templates = catalog.get_all()
        assert len(templates) >= 8

    def test_template_has_required_keys(self):
        for tmpl in catalog.get_all():
            assert 'slug' in tmpl
            assert 'display_name' in tmpl
            assert 'description' in tmpl
            assert 'tags' in tmpl
            assert 'difficulty' in tmpl
            assert 'agent_count' in tmpl
            assert 'doc' in tmpl

    def test_difficulty_values_valid(self):
        valid = {'beginner', 'intermediate', 'advanced'}
        for tmpl in catalog.get_all():
            assert tmpl['difficulty'] in valid, f"{tmpl['slug']} has invalid difficulty"

    def test_sorted_by_difficulty_then_name(self):
        order = {'beginner': 0, 'intermediate': 1, 'advanced': 2}
        templates = catalog.get_all()
        for i in range(len(templates) - 1):
            a, b = templates[i], templates[i + 1]
            rank_a = order.get(a['difficulty'], 99)
            rank_b = order.get(b['difficulty'], 99)
            assert (rank_a, a['display_name']) <= (rank_b, b['display_name'])

    def test_get_by_slug_found(self):
        slug = catalog.get_all()[0]['slug']
        tmpl = catalog.get_by_slug(slug)
        assert tmpl is not None
        assert tmpl['slug'] == slug

    def test_get_by_slug_missing(self):
        assert catalog.get_by_slug('nonexistent-slug-xyz') is None

    def test_each_doc_has_schema_version(self):
        for tmpl in catalog.get_all():
            assert tmpl['doc'].get('schema_version') == 1, f"{tmpl['slug']} missing schema_version"

    def test_each_doc_has_agents_list(self):
        for tmpl in catalog.get_all():
            assert isinstance(tmpl['doc'].get('agents'), list)
            assert len(tmpl['doc']['agents']) > 0

    def test_each_doc_has_links_list(self):
        for tmpl in catalog.get_all():
            assert isinstance(tmpl['doc'].get('links'), list)

    def test_agent_count_matches_doc(self):
        for tmpl in catalog.get_all():
            assert tmpl['agent_count'] == len(tmpl['doc']['agents'])


class TestGalleryRoute:
    def test_gallery_redirects_unauthenticated(self, client):
        resp = client.get('/template-library/')
        assert resp.status_code in (302, 401)

    def test_gallery_accessible_when_logged_in(self, auth_client):
        resp = auth_client.get('/template-library/')
        assert resp.status_code == 200
        assert b'Template Library' in resp.data

    def test_gallery_shows_all_templates(self, auth_client):
        resp = auth_client.get('/template-library/')
        assert resp.status_code == 200
        templates = catalog.get_all()
        for tmpl in templates:
            assert tmpl['display_name'].encode() in resp.data

    def test_gallery_shows_difficulty_badges(self, auth_client):
        resp = auth_client.get('/template-library/')
        assert b'beginner' in resp.data or b'intermediate' in resp.data or b'advanced' in resp.data

    def test_gallery_shows_import_buttons(self, auth_client):
        resp = auth_client.get('/template-library/')
        assert b'Import Template' in resp.data


class TestImportRoute:
    def test_import_redirects_unauthenticated(self, client):
        resp = client.post('/template-library/01_rss_to_email/import')
        assert resp.status_code in (302, 401)

    def test_import_creates_scenario(self, auth_client, db_session):
        from app.models import Scenario
        resp = auth_client.post(
            '/template-library/01_rss_to_email/import',
            follow_redirects=True,
        )
        assert resp.status_code == 200
        scenarios = db_session.query(Scenario).all()
        assert len(scenarios) == 1
        assert 'RSS to Email Digest' in scenarios[0].name

    def test_import_creates_correct_agent_count(self, auth_client, db_session):
        from app.models import Job
        auth_client.post(
            '/template-library/01_rss_to_email/import',
            follow_redirects=True,
        )
        jobs = db_session.query(Job).all()
        assert len(jobs) == 3

    def test_import_creates_links(self, auth_client, db_session):
        from app.models import AgentLink
        auth_client.post(
            '/template-library/01_rss_to_email/import',
            follow_redirects=True,
        )
        links = db_session.query(AgentLink).all()
        assert len(links) == 2

    def test_import_shows_success_flash(self, auth_client):
        resp = auth_client.post(
            '/template-library/01_rss_to_email/import',
            follow_redirects=True,
        )
        assert b'imported as' in resp.data or b'RSS to Email Digest' in resp.data

    def test_import_nonexistent_slug_redirects(self, auth_client):
        resp = auth_client.post(
            '/template-library/nonexistent-slug-xyz/import',
            follow_redirects=True,
        )
        assert resp.status_code == 200
        assert b'not found' in resp.data.lower() or b'Template Library' in resp.data

    def test_import_all_templates_succeed(self, auth_client, db_session):
        from app.models import Scenario
        templates = catalog.get_all()
        for tmpl in templates:
            resp = auth_client.post(
                f'/template-library/{tmpl["slug"]}/import',
                follow_redirects=True,
            )
            assert resp.status_code == 200, f"Import failed for {tmpl['slug']}"

        count = db_session.query(Scenario).count()
        assert count == len(templates)

    def test_import_same_template_twice_gets_unique_name(self, auth_client, db_session):
        from app.models import Scenario
        auth_client.post('/template-library/01_rss_to_email/import', follow_redirects=True)
        auth_client.post('/template-library/01_rss_to_email/import', follow_redirects=True)
        scenarios = db_session.query(Scenario).all()
        assert len(scenarios) == 2
        names = {s.name for s in scenarios}
        assert len(names) == 2


RSS_ITEM = {'title': 'python news', 'link': 'https://example.com/1',
            'summary': 'A summary', 'id': '1'}


def _response(body, content_type):
    raw = body.encode()
    resp = MagicMock(status_code=200, text=body, encoding='utf-8', ok=True,
                     url='https://example.com', headers={'content-type': content_type})
    resp.elapsed.total_seconds.return_value = 0.1
    resp.iter_content.return_value = [raw]
    resp.json.side_effect = lambda: json.loads(body)
    return resp


class TestTemplatesWork:
    """Bundled templates must have configs their agents accept, and fill in their messages."""

    @pytest.mark.parametrize('slug', [t['slug'] for t in catalog.get_all()])
    def test_agent_configs_are_valid(self, app, slug):
        for agent in catalog.get_by_slug(slug)['doc']['agents']:
            cls = agent_registry.get_agent_class(agent['job_type'])
            cls(agent_id=0, config=agent['config'], user_id=0).validate_config()

    def _import(self, slug, user):
        scenario, _ = import_scenario(catalog.get_by_slug(slug)['doc'], user.id)
        return {j.name: j for j in db.session.query(Job).filter_by(scenario_id=scenario.id)}

    def _run(self, job):
        """Run a job and everything downstream; return the emails sent as (subject, body)."""
        def run():
            result = AgentService(db.session).run_agent(
                agent_id=job.id, manual=True, propagate=True)
            assert result['success'], result
        return self._emails_sent_by(run)

    def _emails_sent_by(self, action):
        with patch('app.agents.types.email_agent.smtplib.SMTP') as smtp:
            action()
            sendmail = smtp.return_value.__enter__.return_value.sendmail
            messages = [message_from_string(c.args[2]) for c in sendmail.call_args_list]
        return [(str(make_header(decode_header(m['Subject']))),
                 m.get_payload(decode=True).decode()) for m in messages]

    @pytest.mark.parametrize('slug, agent, subject, body', [
        ('01_rss_to_email', 'RSS Fetcher', 'Daily RSS Digest: python news',
         'python news\n\nhttps://example.com/1\n\nA summary'),
        ('03_rss_keyword_filter', 'RSS Fetcher', 'Keyword match: python news',
         'python news\n\nhttps://example.com/1'),
        ('06_multi_feed_aggregator', 'Feed B', 'Multi-feed digest: python news',
         'python news\n\nhttps://example.com/1\n\nA summary'),
    ])
    def test_rss_emails(self, db_session, test_user, slug, agent, subject, body):
        jobs = self._import(slug, test_user)
        feed = MagicMock(bozo=False, entries=[feedparser.FeedParserDict(RSS_ITEM)],
                         feed=feedparser.FeedParserDict(title='Feed'))
        with patch('app.agents.types.rss_agent.feedparser.parse', return_value=feed):
            assert self._run(jobs[agent]) == [(subject, body)]

    @pytest.mark.parametrize('status, sent', [('degraded', 1), ('ok', 0)])
    def test_api_monitor_email(self, db_session, test_user, status, sent):
        jobs = self._import('04_api_monitor', test_user)
        resp = _response(json.dumps({'status': status}), 'application/json')
        with patch('app.agents.types.api_call_agent.requests.request', return_value=resp), \
                patch('app.agents.types.api_call_agent.requests.get', return_value=resp):
            emails = self._run(jobs['API Poller'])
        assert len(emails) == sent
        if sent:
            assert emails[0][0] == 'API Alert: status=degraded'
            assert 'returned status: degraded' in emails[0][1]
            assert '"status": "degraded"' in emails[0][1]

    def test_web_scrape_email_and_datastore(self, db_session, test_user):
        jobs = self._import('05_web_scrape_to_datastore', test_user)
        resp = _response('<html><title>My "Page"</title></html>', 'text/html')
        with patch('app.agents.types.web_fetch_agent.requests.get', return_value=resp):
            [(subject, body)] = self._run(jobs['Web Fetcher'])
        assert subject == 'Scrape complete: My "Page"'
        assert body.startswith('Page title: My "Page"\nURL: https://example.com\nFetched on: ')
        assert not body.endswith(': ')
        row = db.session.query(DataStore).one()
        assert row.key == 'My "Page"'
        assert row.value

    @pytest.mark.parametrize('payload, urgent', [
        ({'priority': 'urgent'}, True),
        ({'priority': 'low'}, False),
        ({}, False),
    ])
    def test_content_router_sends_each_event_one_way(
            self, client, db_session, test_user, payload, urgent):
        jobs = self._import('07_content_router', test_user)
        receiver = jobs['Webhook Receiver']
        url = f"/webhooks/{receiver.id}/{receiver.config['secret_token']}"
        body = {'title': 'Disk full', 'link': 'https://example.com/1', **payload}
        expected = [('URGENT: Disk full', 'Priority alert: Disk full\n\nhttps://example.com/1')]
        emails = self._emails_sent_by(lambda: client.post(url, json=body))
        assert emails == (expected if urgent else [])
        assert db.session.query(DelayedEvent).count() == (0 if urgent else 1)

    def test_content_router_releases_delayed_event_to_slack(self, client, db_session, test_user):
        jobs = self._import('07_content_router', test_user)
        receiver, delay = jobs['Webhook Receiver'], jobs['Delay 30 min']
        assert delay.schedule_cron
        client.post(f"/webhooks/{receiver.id}/{receiver.config['secret_token']}",
                    json={'title': 'FYI', 'link': 'https://example.com/1', 'priority': 'low'})

        def run_delay():
            """Run the agent the way the scheduler does; return the Slack messages sent."""
            with patch('app.agents.types.slack_agent.requests.post') as post:
                post.return_value.status_code = 200
                result = AgentService(db.session).run_agent(agent_id=delay.id)
            assert result['success'], result
            return [c.kwargs['json']['text'] for c in post.call_args_list]

        assert run_delay() == []  # Not due yet
        db.session.query(DelayedEvent).update({'release_at': utcnow() - timedelta(minutes=1)})
        db.session.commit()
        assert run_delay() == ['*FYI*\nhttps://example.com/1']
        assert run_delay() == []  # Released only once

    def test_webhook_forwarded_to_slack(self, client, db_session, test_user):
        receiver = self._import('02_webhook_to_slack', test_user)['Webhook Receiver']
        with patch('app.agents.types.slack_agent.requests.post') as post:
            post.return_value.status_code = 200
            resp = client.post(f"/webhooks/{receiver.id}/{receiver.config['secret_token']}",
                               json={'build': 'passed'})
        assert resp.status_code == 200
        assert post.call_args.kwargs['json']['text'] == (
            '*New event received*\n{\n  "build": "passed"\n}')

    def test_imap_message_forwarded_to_telegram(self, db_session, test_user):
        agents = catalog.get_by_slug('08_imap_to_telegram')['doc']['agents']
        config = next(a['config'] for a in agents if a['job_type'] == 'telegram_agent')
        event = Event(agent_id=1, agent_type='imap_agent', user_id=test_user.id, metadata={},
                      payload={'subject': 'Alert: disk', 'body_text': 'Disk is full'})
        with patch('app.agents.types.telegram_agent.requests.post') as post:
            TelegramAgent(agent_id=0, config=config, user_id=test_user.id).act([event])
        assert post.call_args.kwargs['json']['text'] == '*Alert: disk*\n\nDisk is full'

    @pytest.mark.parametrize('order', [
        ('Current Weather', 'Daily Forecast'), ('Daily Forecast', 'Current Weather')])
    def test_weather_report_combines_both_calls(self, db_session, test_user, order):
        jobs = self._import('11_daily_weather_report', test_user)
        CredentialService(db.session).create_credential(
            test_user.id, 'openweather_key', 'test-key')
        zone = {'timezone': 'America/New_York', 'timezone_offset': -18000}
        now = 1798293650  # 2026-12-26 09:00:50 in New York
        current = {**zone, 'data': [{
            'dt': now, 'sunrise': now - 6000, 'sunset': now + 27600, 'temp': 6.4,
            'feels_like': 2.52, 'humidity': 76, 'clouds': 100, 'wind_speed': 6.42,
            'wind_deg': 129, 'weather': [{'description': 'moderate rain'}]}]}
        # Yesterday, today, tomorrow: the report must use today's record.
        daily = {**zone, 'data': [
            {'dt': now + days * 86400, 'temp': {'min': low, 'max': high}, 'pop': pop}
            for days, low, high, pop in [(-1, 0, 1, 0), (0, 3.1, 9.7, 0.96), (1, 20, 30, 0.5)]]}
        urls = []

        def fetch(method, url, **kwargs):
            urls.append(url)
            data = current if '/onecall/current?' in url else daily
            return _response(json.dumps(data), 'application/json')

        with patch('app.agents.types.api_call_agent.requests.request', side_effect=fetch):
            assert self._run(jobs[order[0]]) == []  # Waits for the other call
            [(subject, body)] = self._run(jobs[order[1]])
        assert all('appid=test-key' in url for url in urls)
        assert subject.startswith('The weather for ') and subject.endswith(' in New York')
        assert body.startswith('Moderate rain, 44°F (feels like 37°F)\n\n'
                               'High: 49°F\nLow: 38°F\nChance of rain: 96%\n\n')
        assert 'Wind: 14 mph from the SE\n' in body
        assert body.endswith('As of 9:00 AM')
