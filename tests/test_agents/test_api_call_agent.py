"""Tests for APICallAgent."""

import pytest

from app.agents.types.api_call_agent import _is_json_content_type


@pytest.mark.parametrize('content_type, expected', [
    ('application/json', True),
    ('application/json; charset=utf-8', True),
    ('application/geo+json', True),
    ('Application/Problem+JSON; charset=utf-8', True),
    ('text/html', False),
    ('text/plain; note=application/json', False),
    ('', False),
])
def test_is_json_content_type(content_type, expected):
    assert _is_json_content_type(content_type) is expected
