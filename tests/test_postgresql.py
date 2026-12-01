from sqlalchemy import create_engine
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateTable

from config import normalize_database_uri
from database.models import db


def test_postgresql_url_uses_psycopg_and_preserves_ssl_configuration():
    uri = normalize_database_uri(
        "postgres://gatekeeper:secret@db.example.test:5432/gatekeeper",
        postgres_sslmode="verify-full",
    )

    parsed = make_url(uri)
    assert parsed.drivername == "postgresql+psycopg"
    assert parsed.username == "gatekeeper"
    assert parsed.password == "secret"
    assert parsed.database == "gatekeeper"
    assert parsed.query["sslmode"] == "verify-full"


def test_explicit_postgresql_ssl_mode_is_not_overridden():
    uri = normalize_database_uri(
        "postgresql://gatekeeper:secret@db.example.test/gatekeeper"
        "?sslmode=require",
        postgres_sslmode="verify-full",
    )

    assert make_url(uri).query["sslmode"] == "require"


def test_all_model_tables_compile_for_postgresql():
    for table in db.metadata.sorted_tables:
        ddl = str(CreateTable(table).compile(dialect=postgresql.dialect()))
        assert f"CREATE TABLE {table.name}" in ddl


def test_psycopg_driver_creates_postgresql_engine_without_connecting():
    engine = create_engine(
        "postgresql+psycopg://gatekeeper:secret@localhost/gatekeeper"
    )
    try:
        assert engine.dialect.name == "postgresql"
        assert engine.dialect.driver == "psycopg"
    finally:
        engine.dispose()
