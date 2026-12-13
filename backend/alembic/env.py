"""Alembic environment configuration supporting SQLite and PostgreSQL."""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, event, pool

import app.models  # noqa: F401 - register all ORM tables on Base.metadata
from app.core.config import settings
from app.core.database import Base

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    context.configure(
        url=settings.database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=settings.is_sqlite,
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    connect_args = {"check_same_thread": False} if settings.is_sqlite else {}
    connectable = create_engine(
        settings.database_url,
        poolclass=pool.NullPool,
        connect_args=connect_args,
    )

    if settings.is_sqlite:
        @event.listens_for(connectable, "connect")
        def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    with connectable.connect() as connection:
        if settings.is_sqlite:
            connection.commit()
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            connection.commit()
            # Alembic's SQLite batch operations rebuild parent tables. SQLite treats
            # DROP/RENAME as row deletes with foreign_keys enabled, which can cascade
            # real data or reject valid transient references. Preflight runs first in
            # each revision; FK enforcement is restored and validated immediately after.
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
            connection.commit()
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_as_batch=settings.is_sqlite,
            compare_type=True,
        )

        try:
            with context.begin_transaction():
                context.run_migrations()
        finally:
            if settings.is_sqlite:
                connection.rollback()
                connection.exec_driver_sql("PRAGMA foreign_keys=ON")
                connection.commit()
        if settings.is_sqlite:
            violations = connection.exec_driver_sql("PRAGMA foreign_key_check").all()
            if violations:
                counts: dict[str, int] = {}
                for violation in violations:
                    table_name = str(violation[0])
                    counts[table_name] = counts.get(table_name, 0) + 1
                summary = ", ".join(f"{table}: {count}" for table, count in sorted(counts.items()))
                raise RuntimeError(f"SQLite foreign_key_check failed after migration: {summary}")


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
