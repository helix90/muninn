"""User-supplied agent templates must render in the Jinja2 sandbox.

Before the fix, a template such as
    {{ cycler.__init__.__globals__.os.popen('id').read() }}
saved in any agent's config executed shell commands on the server.
"""

import ast
import pathlib

import pytest
from jinja2.exceptions import SecurityError

from app.agents.templating import make_env, sandboxed_template
from app.agents.types.api_call_agent import APICallAgent
from app.agents.types.datastore_write_agent import DataStoreWriteAgent
from app.agents.types.discord_webhook_agent import DiscordWebhookAgent
from app.agents.types.dropbox_write_agent import DropboxWriteAgent
from app.agents.types.email_agent import EmailAgent
from app.agents.types.http_post_agent import HTTPPostAgent
from app.agents.types.jabber_agent import JabberAgent
from app.agents.types.mqtt_publisher_agent import MqttPublisherAgent
from app.agents.types.slack_agent import SlackAgent
from app.agents.types.telegram_agent import TelegramAgent
from app.agents.types.template_agent import TemplateAgent

AGENT_TYPES_DIR = pathlib.Path(__file__).resolve().parent.parent / 'app' / 'agents' / 'types'


def _payload(marker):
    return ("{{ cycler.__init__.__globals__.os.popen('touch " + str(marker) + "; id').read() }}")


class _Stub:
    """Minimal stand-in for an agent instance so render helpers can be called directly."""
    agent_id = 0
    user_id = None

    def log(self, *args, **kwargs):
        pass


# (agent class, render method name, extra positional args after (template, context))
RENDERERS = [
    (APICallAgent, '_render_template', ('url',)),
    (DataStoreWriteAgent, '_render', ()),
    (DiscordWebhookAgent, '_render_template', ('content',)),
    (DropboxWriteAgent, '_render', ()),
    (EmailAgent, '_render_template', ()),
    (HTTPPostAgent, '_render_template', ()),
    (JabberAgent, '_render_template', ()),
    (MqttPublisherAgent, '_render_template', ('message',)),
    (SlackAgent, '_render', ()),
    (TelegramAgent, '_render', ()),
]


@pytest.mark.parametrize('agent_cls, method, extra', RENDERERS,
                         ids=[r[0].__name__ for r in RENDERERS])
def test_agent_renderer_blocks_code_execution(agent_cls, method, extra, tmp_path):
    marker = tmp_path / 'pwned'
    render = getattr(agent_cls, method)
    try:
        result = render(_Stub(), _payload(marker), {}, *extra)
    except SecurityError:
        result = None
    assert not marker.exists(), f'{agent_cls.__name__} executed a shell command from a template'
    assert 'uid=' not in str(result)


def test_template_agent_blocks_code_execution(app, test_job, tmp_path):
    from app.extensions import db
    from app.models import Event
    marker = tmp_path / 'pwned'
    with app.app_context():
        event = Event(agent_id=test_job.id, agent_type='x', user_id=test_job.user_id,
                      payload={}, metadata={})
        db.session.add(event)
        db.session.commit()
        agent = TemplateAgent(agent_id=test_job.id, user_id=test_job.user_id, config={
            'template': _payload(marker), 'output_field': 'r', 'preserve_original': False})
        out = agent.process([event])
        assert not marker.exists()
        assert all('uid=' not in str(e.payload.get('r')) for e in out)


def test_sandbox_still_renders_normal_templates():
    assert sandboxed_template('{{ name|upper }} has {{ items|length }}').render(
        name='muninn', items=[1, 2]) == 'MUNINN has 2'
    env = make_env(finalize=lambda x: x if x is not None else '')
    assert env.from_string('[{{ missing }}]{% for i in range(3) %}{{ i }}{% endfor %}').render(
        missing=None) == '[]012'


def test_agent_types_never_use_unsandboxed_jinja():
    """Guard: agent code must go through app.agents.templating."""
    offenders = []
    for path in sorted(AGENT_TYPES_DIR.glob('*.py')):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith('jinja2'):
                bad = {a.name for a in node.names} & {'Environment', 'Template'}
                if bad:
                    offenders.append(f'{path.name}: imports {sorted(bad)} from {node.module}')
            if isinstance(node, ast.Attribute) and node.attr in ('Environment', 'Template') \
                    and isinstance(node.value, ast.Name) and node.value.id == 'jinja2':
                offenders.append(f'{path.name}:{node.lineno}: jinja2.{node.attr}')
    assert not offenders, 'Use app.agents.templating instead:\n' + '\n'.join(offenders)
