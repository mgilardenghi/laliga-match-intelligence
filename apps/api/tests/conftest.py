"""Shared fixtures for the API test suite.

Two guarantees hold for every API test.

The first is that neither importing this module nor collecting the suite touches
a database. Nothing here calls ``Settings()``, ``make_engine`` or
``upgrade_to_head`` at import time: those calls live inside the session-scoped
``api_engine`` fixture, which only runs when a test asks for it. ``make test``
therefore runs the whole unit suite with no PostgreSQL reachable, and a
collection error there means a fixture connected too early.

The second is that a test needing a live PostgreSQL states its requirements
instead of degrading. ``api_engine`` gets its database from
:func:`lmi_core.db.testing.fresh_database`, which raises when the environment is
not explicitly disposable or a ``POSTGRES_*`` variable is unset. It never skips:
an integration run without a database is a configuration error, and a silent skip
would report a green suite that proved nothing.

The database-backed fixtures keep every test inside one transaction that is
always rolled back, so a test sees only its own rows even though the suite
shares one database.
"""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from lmi_api.db import get_session
from lmi_api.main import create_app
from lmi_core.db.testing import fresh_database
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session


@pytest.fixture(scope="session")
def api_engine() -> Iterator[Engine]:
    """Yield an engine for a fresh database, migrated to head and not seeded.

    The database is recreated once per session, so what a test sees does not
    depend on what the server already held.
    """
    with fresh_database(seeded=False) as fresh:
        yield fresh.engine


@pytest.fixture
def db_session(api_engine: Engine) -> Iterator[Session]:
    """Yield a session whose every write is rolled back when the test ends.

    One outer transaction is opened on a dedicated connection and the session
    joins it, so each ``flush()`` of a factory becomes a savepoint inside that
    transaction and no row is ever committed. The outer transaction is rolled
    back in ``finally`` whatever the test did, so a test never sees another
    test's rows, the order of the tests does not matter, and two consecutive
    runs of the suite start and end in the same database state.
    """
    connection: Connection = api_engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()


@pytest.fixture
def api_client(db_session: Session) -> Iterator[TestClient]:
    """Yield a client of the application that reads through ``db_session``.

    The dependency override replaces the request-scoped session of the
    application with the one this test owns, so every request made through the
    client reads inside the test's outer transaction: rows a factory flushed are
    visible to the endpoint, and nothing the endpoint does can outlive the test.

    The client is entered as a context manager so the application lifespan runs
    before the first request, as it does in a deployed process. The overrides are
    cleared afterwards, so an application instance never keeps a session that
    belongs to a finished test.
    """
    application = create_app()
    application.dependency_overrides[get_session] = lambda: db_session
    try:
        with TestClient(application) as client:
            yield client
    finally:
        application.dependency_overrides.clear()
