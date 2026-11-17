import os
import pytest
from app.database import normalize_database_url
from app.config import Settings


def test_normalize_postgres_legacy_scheme():
    """Verify postgres:// is rewritten to postgresql+psycopg2:// for SQLAlchemy 2.x."""
    url = "postgres://usr:pwd@ep-xy.render.com:5432/lexflow_prod"
    expected = "postgresql+psycopg2://usr:pwd@ep-xy.render.com:5432/lexflow_prod"
    assert normalize_database_url(url) == expected


def test_normalize_postgresql_generic_scheme():
    """Verify postgresql:// without driver is rewritten to postgresql+psycopg2://."""
    url = "postgresql://usr:pwd@ep-xy.render.com:5432/lexflow_prod"
    expected = "postgresql+psycopg2://usr:pwd@ep-xy.render.com:5432/lexflow_prod"
    assert normalize_database_url(url) == expected


def test_preserve_explicit_driver_scheme():
    """Verify URLs with explicit driver (e.g. psycopg2 or asyncpg) are preserved."""
    url = "postgresql+psycopg2://usr:pwd@localhost:5432/testdb"
    assert normalize_database_url(url) == url

    async_url = "postgresql+asyncpg://usr:pwd@localhost:5432/testdb"
    assert normalize_database_url(async_url) == async_url


def test_preserve_sqlite_scheme():
    """Verify SQLite URLs are preserved intact."""
    url = "sqlite:///./storage/lexflow.db"
    assert normalize_database_url(url) == url

    mem_url = "sqlite:///:memory:"
    assert normalize_database_url(mem_url) == mem_url


def test_handle_empty_and_whitespace():
    """Verify empty, None, or whitespace-padded URLs are handled safely."""
    assert normalize_database_url("") == ""
    assert normalize_database_url(None) is None
    padded = "  postgres://u:p@h:5432/d  "
    assert normalize_database_url(padded) == "postgresql+psycopg2://u:p@h:5432/d"


def test_settings_normalizes_database_url(monkeypatch):
    """Verify Settings._normalize_database_url properly applies during initialization."""
    monkeypatch.setenv("DATABASE_URL", "postgres://testuser:testpass@host.render.com:5432/testdb")
    s = Settings()
    assert s.DATABASE_URL == "postgresql+psycopg2://testuser:testpass@host.render.com:5432/testdb"
