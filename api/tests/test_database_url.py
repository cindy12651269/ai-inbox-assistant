import pytest

from app.db.session import database_url


@pytest.mark.parametrize("prefix", ["postgresql://", "postgres://"])
def test_a_hosts_address_uses_the_installed_driver(prefix):
    assert database_url(f"{prefix}u:p@host/db?sslmode=require") == (
        "postgresql+psycopg://u:p@host/db?sslmode=require"
    )


def test_other_addresses_are_left_alone():
    for url in ("postgresql+psycopg://u@h/db", "sqlite:///x.db"):
        assert database_url(url) == url
