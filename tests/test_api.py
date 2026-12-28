import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from backend.app.api.health import EXPECTED_REVISION
from backend.app.core.settings import ROOT, Settings
from backend.app.main import create_app


@pytest.fixture(scope="module")
def database_url(tmp_path_factory):
    database = tmp_path_factory.mktemp("api") / "smoke.db"
    url = f"sqlite+aiosqlite:///{database.as_posix()}"
    env = {**os.environ, "DATABASE_URL": url, "APP_ENV": "test"}
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return url


def settings(url):
    return Settings(
        _env_file=None,
        database_url=url,
        redis_url="",
        qdrant_url="",
        app_env="test",
        llm_api_key="private-sentinel-credential",
    )


def test_liveness_readiness_metadata_and_secret_boundary(database_url):
    with TestClient(create_app(settings(database_url))) as client:
        assert client.get("/api/health/live").json()["status"] == "alive"
        ready = client.get("/api/health/ready")
        assert ready.status_code == 200
        assert ready.json()["components"]["database"]["revision"] == EXPECTED_REVISION
        assert ready.json()["components"]["redis"]["status"] == "not_configured"
        response = client.get("/api/meta")
        assert response.json()["llm_configured"] is True
        assert response.json()["storage"] == "sqlite_smoke"
        assert response.json()["simulation_only"] is True
        assert "private-sentinel-credential" not in response.text + ready.text
        assert "reasoning_content" not in response.text


def test_readiness_requires_migrations_even_when_database_connects(tmp_path):
    url = f"sqlite+aiosqlite:///{(tmp_path / 'empty.db').as_posix()}"
    with TestClient(create_app(settings(url))) as client:
        assert client.get("/api/health/live").status_code == 200
        r = client.get("/api/health/ready")
        assert r.status_code == 503
        assert r.json()["components"]["database"]["code"] == "DEPENDENCY_UNAVAILABLE"
        assert str(tmp_path) not in r.text


def test_cors_allows_only_configured_origins(database_url):
    with TestClient(create_app(settings(database_url))) as client:
        allowed = client.get("/api/meta", headers={"Origin": "http://127.0.0.1:5180"})
        denied = client.get("/api/meta", headers={"Origin": "https://untrusted.invalid"})
        assert allowed.headers["access-control-allow-origin"] == "http://127.0.0.1:5180"
        assert "access-control-allow-origin" not in denied.headers


def test_dependency_error_does_not_expose_urls(database_url, monkeypatch):
    async def broken(engine):
        raise RuntimeError("redis://user:password@host and secret payload")

    monkeypatch.setattr("backend.app.api.health.probe_database", broken)
    with TestClient(create_app(settings(database_url))) as client:
        response = client.get("/api/health/ready")
        assert response.status_code == 503
        assert "password" not in response.text and "secret" not in response.text


def test_production_disallows_sqlite_and_requires_services():
    with pytest.raises(ValueError, match="PostgreSQL"):
        Settings(_env_file=None, app_env="production", database_url="sqlite+aiosqlite://")
    with pytest.raises(ValueError, match="Redis and Qdrant"):
        Settings(
            _env_file=None,
            app_env="production",
            service_profile="full",
            database_url="postgresql+psycopg://localhost/test",
            redis_url="",
            qdrant_url="",
        )


def test_secret_alias_and_configuration_are_masked(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "secret-alias-sentinel")
    s = Settings(_env_file=None)
    assert s.llm_configured
    assert s.llm_api_key.get_secret_value() == "secret-alias-sentinel"
    assert "secret-alias-sentinel" not in repr(s)
