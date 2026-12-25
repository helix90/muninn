"""
Sandboxed Jinja2 rendering for user-supplied agent templates.

Agent configs (message templates, URLs, payloads...) are written by users, so
they must never be rendered with a plain ``jinja2.Environment`` / ``Template``:
those allow ``{{ cycler.__init__.__globals__.os.popen('id').read() }}`` and
similar, i.e. arbitrary code execution on the server.

Always build templates through ``make_env()`` or ``sandboxed_template()``.
``tests/test_template_sandbox.py`` enforces this for ``app/agents/types``.
"""

from jinja2 import BaseLoader
from jinja2.sandbox import SandboxedEnvironment


def make_env(**kwargs) -> SandboxedEnvironment:
    """Return a sandboxed Environment (accepts the usual Environment kwargs)."""
    kwargs.setdefault('loader', BaseLoader())
    return SandboxedEnvironment(**kwargs)


def sandboxed_template(source: str, globals: dict = None):
    """Sandboxed drop-in for ``jinja2.Template(source)``.

    ``globals`` are extra names made available to the template; variables passed
    to ``render()`` take precedence over them.
    """
    return make_env().from_string(source, globals=globals)
