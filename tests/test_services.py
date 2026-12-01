import pytest


@pytest.mark.containers
def test_postgres_service_is_reachable(postgres_url: str) -> None:
    import psycopg

    with psycopg.connect(postgres_url) as conn:
        extensions = {
            row[0] for row in conn.execute("select name from pg_available_extensions")
        }
    assert {"pg_trgm", "vector"} <= extensions
