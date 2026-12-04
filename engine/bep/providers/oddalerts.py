"""OddAlerts placeholder.

No public, documented OddAlerts API was verified for this project. Per the brief, this
adapter is only implemented "where supported API access exists". Until the user
confirms API access and documentation, it refuses to run (never returns fake data).
"""
from __future__ import annotations

from .base import NotConfigured, NotSupported


class OddAlerts:
    name = "oddalerts"

    def __init__(self, api_key: str | None):
        if not api_key:
            raise NotConfigured("ODDALERTS_API_KEY not set")
        raise NotSupported("OddAlerts API access/documentation not verified; adapter intentionally disabled")
