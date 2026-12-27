from sqlalchemy.engine import make_url

from backend.app.db import normalize_database_url


def test_managed_postgres_sslmode_is_translated_for_asyncpg_and_other_params_survive():
    normalized = normalize_database_url(
        "postgresql://fan:secret@db.example.test:5432/krikbuzz"
        "?sslmode=require&application_name=krikbuzz-test"
    )
    parsed = make_url(normalized)
    assert parsed.drivername == "postgresql+asyncpg"
    assert parsed.query == {
        "ssl": "require",
        "application_name": "krikbuzz-test",
    }


def test_legacy_postgres_scheme_also_normalizes():
    normalized = normalize_database_url(
        "postgres://fan:secret@db.example.test/krikbuzz?sslmode=require&connect_timeout=5"
    )
    parsed = make_url(normalized)
    assert parsed.drivername == "postgresql+asyncpg"
    assert parsed.query["ssl"] == "require"
    assert parsed.query["connect_timeout"] == "5"
