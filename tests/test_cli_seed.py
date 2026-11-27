"""flask seed-db must not create a well-known admin login."""

import re

from app.extensions import db
from app.models import User


def _password_from(output):
    m = re.search(r'password: (\S+)', output)
    return m.group(1) if m else None


def test_seed_generates_random_password(app, runner):
    result = runner.invoke(args=['seed-db'])
    assert result.exit_code == 0, result.output
    password = _password_from(result.output)
    assert password and len(password) >= 16
    with app.app_context():
        user = db.session.query(User).filter_by(username='admin').one()
        assert user.check_password(password)
        assert not user.check_password('admin123456')


def test_seed_passwords_differ_between_runs(app, runner):
    first = _password_from(runner.invoke(args=['seed-db']).output)
    with app.app_context():
        db.session.query(User).filter_by(username='admin').one()
    second = _password_from(runner.invoke(args=['seed-db', '--username', 'admin2',
                                                '--email', 'admin2@muninn.local']).output)
    assert first and second and first != second


def test_seed_accepts_explicit_credentials(app, runner):
    result = runner.invoke(args=['seed-db', '--username', 'demo', '--email', 'demo@example.com',
                                 '--password', 'correct-horse-battery'])
    assert result.exit_code == 0, result.output
    assert 'correct-horse-battery' not in result.output
    with app.app_context():
        assert db.session.query(User).filter_by(username='demo').one().check_password(
            'correct-horse-battery')


def test_seed_refuses_existing_user(app, runner, test_user):
    result = runner.invoke(args=['seed-db', '--username', 'testuser'])
    assert result.exit_code != 0
    assert 'already exists' in result.output
