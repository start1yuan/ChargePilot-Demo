import time

from sqlalchemy import event
from sqlalchemy.ext.asyncio import create_async_engine

from backend.app.core.settings import Settings


def make_engine(settings: Settings):
    engine = create_async_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True,
        echo=False,
    )

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def started(conn, cursor, statement, parameters, context, executemany):
        from backend.app.agent.performance import current

        context._chargepilot_perf = current.get()
        context._chargepilot_started = time.perf_counter()

    @event.listens_for(engine.sync_engine, "after_cursor_execute")
    def completed(conn, cursor, statement, parameters, context, executemany):
        if perf := context._chargepilot_perf:
            perf.count("sql_statements")
            perf.add("db_cursor", (time.perf_counter() - context._chargepilot_started) * 1000)

    if engine.dialect.name == "sqlite":

        @event.listens_for(engine.sync_engine, "connect")
        def configure_sqlite(dbapi_connection, connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=15000")
            cursor.close()

    return engine
