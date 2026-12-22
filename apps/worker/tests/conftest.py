"""Shared fixtures for the worker test suite.

Two guarantees hold for every worker test.

The first is that no test can reach the network. A single autouse fixture replaces
``httpx.HTTPTransport.handle_request``, the only place where ``httpx`` opens a
socket, with a function that raises :class:`RuntimeError`. ``httpx.MockTransport``
overrides that method itself, so a test that wants a transport substitutes its own
handler and is unaffected.

The second is that the tests needing a live PostgreSQL fail, never skip, without
a disposable one. ``migrated_engine`` starts each test from a migrated and
seeded copy made by :func:`lmi_core.db.testing.fresh_database`.
"""

from collections.abc import Iterator
from dataclasses import dataclass

import httpx
import pytest
from lmi_core.config import Settings
from lmi_core.db.session import session_factory
from lmi_core.db.testing import fresh_database
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker


@pytest.fixture(autouse=True)
def no_live_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse every real HTTP request for the whole worker suite."""

    def refuse_request(transport: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        raise RuntimeError("live network disabled in tests")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse_request)


@dataclass(frozen=True)
class MigratedDatabase:
    """A migrated, seeded, disposable database and the tools to query it."""

    engine: Engine
    settings: Settings
    factories: sessionmaker[Session]


@pytest.fixture
def migrated_engine() -> Iterator[MigratedDatabase]:
    """Yield a fresh migrated and seeded database."""
    with fresh_database(seeded=True) as fresh:
        yield MigratedDatabase(
            engine=fresh.engine,
            settings=fresh.settings,
            factories=session_factory(fresh.engine),
        )
