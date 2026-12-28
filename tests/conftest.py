import asyncio

import pytest
from fastapi.testclient import TestClient

from backend.app.core.settings import Settings
from backend.app.db.models import Base
from backend.app.db.session import make_engine
from backend.app.main import create_app
from scripts.seed_business_data import seed


@pytest.fixture
def client(tmp_path):
    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'business.db').as_posix()}",
        redis_url="",
        qdrant_url="",
        jwt_secret="local-test-signing-secret-with-more-than-32-characters",
    )

    async def init():
        engine = make_engine(settings)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await seed(engine)
        await seed(engine)
        await engine.dispose()

    asyncio.run(init())
    with TestClient(create_app(settings)) as value:
        yield value
