"""WSGI entry point used by PythonAnywhere.

On the PythonAnywhere Web tab, the WSGI configuration file should look like:

    import sys
    path = "/home/fabio2006/oauth-proxy/oauth-proxy"
    if path not in sys.path:
        sys.path.insert(0, path)

    from wsgi import application  # noqa: F401

That is all. We deliberately keep this file tiny so the WSGI config is a
single import line; everything else lives in :mod:`app`.
"""

from __future__ import annotations

from app import app as application

__all__ = ["application"]
