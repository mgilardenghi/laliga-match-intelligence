"""Guards and fresh databases for tests that destroy the database they connect to.

:func:`fresh_database` drops and recreates the configured database, so it must
never point at a database that holds data worth keeping. The single check that
refuses an environment which is not explicitly disposable lives here too.

A disposable test database is configured through the ``POSTGRES_*`` variables,
never through ``DATABASE_URL``: a complete URL is the override a deployment
uses, so a present one is treated as a real database and refused.

The refusal reads ``os.environ`` itself rather than :class:`lmi_core.config.Settings`,
so it happens before any configuration object exists. Because
:class:`pydantic_settings.BaseSettings` matches environment names without regard
to letter case, the check does the same: ``database_url`` set in lower case feeds
``Settings.database_url`` just as ``DATABASE_URL`` does, and an empty value is
still a name the deployment chose to set.

The same rule decides which server and database are dropped, so only the exact
upper-case ``POSTGRES_*`` names are accepted: with two spellings the environment
order picks the winner. libpq also reads its own variables, and
``PGHOSTADDR``, ``PGSERVICE`` and ``PGSERVICEFILE`` can redirect a connection
whose host, port, user and database are explicit, so their presence is refused.
"""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from sqlalchemy.engine import Engine

from lmi_core.config import Settings
from lmi_core.db.alembic_support import upgrade_to_head
from lmi_core.db.seed import seed
from lmi_core.db.session import make_engine

ALLOW_DESTRUCTIVE_TESTS_VARIABLE = "LMI_ALLOW_DESTRUCTIVE_TESTS"
DATABASE_URL_VARIABLE = "DATABASE_URL"
POSTGRES_ENVIRONMENT_VARIABLES = (
    "POSTGRES_HOST",
    "POSTGRES_PORT",
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
    "POSTGRES_DB",
)
LIBPQ_REDIRECT_VARIABLES = ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE")

_built_templates: set[str] = set()


@dataclass(frozen=True)
class FreshDatabase:
    """The configured database, freshly copied from a template."""

    engine: Engine
    settings: Settings


def require_disposable_database() -> None:
    """Refuse to continue unless the target database is explicitly disposable.

    The caller is about to destroy the schema it connects to. The opt-in
    variable records that a human decided the target is a throwaway database,
    and the absence of ``DATABASE_URL`` keeps the target on the ``POSTGRES_*``
    parts the test runner controls.

    Raises:
        RuntimeError: ``LMI_ALLOW_DESTRUCTIVE_TESTS`` is not ``"1"``;
            ``DATABASE_URL`` is present in the environment under any letter case,
            including with an empty value; a ``POSTGRES_*`` target variable is
            spelled other than in upper case; or one of
            :data:`LIBPQ_REDIRECT_VARIABLES` is present. Each message names the
            environment variable and never a value, so it is safe to log.
    """
    if os.environ.get(ALLOW_DESTRUCTIVE_TESTS_VARIABLE) != "1":
        raise RuntimeError(
            f"refusing to run a destructive test: {ALLOW_DESTRUCTIVE_TESTS_VARIABLE} is not 1; "
            "this suite drops the test database, so run it with `make test-integration` "
            f"or set {ALLOW_DESTRUCTIVE_TESTS_VARIABLE}=1 for a throwaway database"
        )
    if any(name.lower() == DATABASE_URL_VARIABLE.lower() for name in os.environ):
        raise RuntimeError(
            f"refusing to run a destructive test: {DATABASE_URL_VARIABLE} is set, in any "
            "letter case; this suite configures its throwaway database through the "
            f"POSTGRES_* variables, so unset {DATABASE_URL_VARIABLE}"
        )
    targets = {name.lower() for name in POSTGRES_ENVIRONMENT_VARIABLES}
    misspelled = sorted(
        name
        for name in os.environ
        if name.lower() in targets and name not in POSTGRES_ENVIRONMENT_VARIABLES
    )
    if misspelled:
        raise RuntimeError(
            "refusing to run a destructive test: "
            + ", ".join(misspelled)
            + " would compete with the upper-case POSTGRES_* variable, so unset it"
        )
    redirects = [name for name in LIBPQ_REDIRECT_VARIABLES if name in os.environ]
    if redirects:
        raise RuntimeError(
            "refusing to run a destructive test: "
            + ", ".join(redirects)
            + " can redirect the connection away from POSTGRES_*, so unset it"
        )


def disposable_settings() -> Settings:
    """Return the settings of the disposable database the environment names.

    Raises:
        RuntimeError: :func:`require_disposable_database` refused, or one of the
            ``POSTGRES_*`` variables is unset. Tests let it propagate rather than
            skip: a run without a database is a configuration error.
    """
    require_disposable_database()
    missing = [name for name in POSTGRES_ENVIRONMENT_VARIABLES if not os.environ.get(name)]
    if missing:
        raise RuntimeError(
            "the integration tests need a live PostgreSQL: "
            + ", ".join(missing)
            + " is not set; run `make test-integration`"
        )
    return Settings()


@contextmanager
def fresh_database(*, seeded: bool) -> Iterator[FreshDatabase]:
    """Recreate the configured database, migrated to head and optionally seeded.

    The first call of a process migrates one template database and, for
    ``seeded``, seeds a second one; every call then copies a template over the
    configured database, terminating the connections still open to it.

    Raises:
        RuntimeError: see :func:`disposable_settings`; raised before any
            connection is opened.
    """
    settings = disposable_settings()
    target = str(settings.postgres_db)
    admin = make_engine(settings.model_copy(update={"postgres_db": "postgres"})).execution_options(
        isolation_level="AUTOCOMMIT"
    )
    try:
        template = f"{target}_template_empty"
        if template not in _built_templates:
            _copy_database(admin, template, source="template1")
            upgrade_to_head(settings.model_copy(update={"postgres_db": template}))
            _built_templates.add(template)
        if seeded:
            empty, template = template, f"{target}_template_seeded"
            if template not in _built_templates:
                _copy_database(admin, template, source=empty)
                engine = make_engine(settings.model_copy(update={"postgres_db": template}))
                try:
                    seed(engine)
                finally:
                    engine.dispose()
                _built_templates.add(template)
        _copy_database(admin, target, source=template)
    finally:
        admin.dispose()

    engine = make_engine(settings)
    try:
        yield FreshDatabase(engine=engine, settings=settings)
    finally:
        engine.dispose()


def _copy_database(admin: Engine, name: str, *, source: str) -> None:
    quote = admin.dialect.identifier_preparer.quote
    with admin.connect() as connection:
        connection.exec_driver_sql(f"DROP DATABASE IF EXISTS {quote(name)} WITH (FORCE)")
        connection.exec_driver_sql(f"CREATE DATABASE {quote(name)} TEMPLATE {quote(source)}")
