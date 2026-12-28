from contextlib import asynccontextmanager
from pathlib import Path

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from sqlalchemy import make_url


@asynccontextmanager
async def checkpointer(settings):
    url = make_url(settings.database_url.get_secret_value())
    if url.drivername.startswith("sqlite"):
        path = Path(url.database).with_suffix(".checkpoints.db")
        path.parent.mkdir(parents=True, exist_ok=True)
        async with AsyncSqliteSaver.from_conn_string(str(path)) as saver:
            await saver.setup()
            yield saver
    else:
        conn = url.set(drivername="postgresql").render_as_string(hide_password=False)
        async with AsyncPostgresSaver.from_conn_string(conn) as saver:
            # Framework schema migrations must not race when two workers start together.
            await saver.conn.execute("SELECT pg_advisory_lock(2026112601)")
            try:
                await saver.setup()
            finally:
                await saver.conn.execute("SELECT pg_advisory_unlock(2026112601)")
            yield saver
