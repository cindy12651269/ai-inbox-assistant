from pathlib import Path

from app.config import DEFAULT_TOKEN_PATH, Settings


def test_from_env_defaults():
    s = Settings.from_env({})
    assert s.database_url is None
    assert s.gmail_token_path == DEFAULT_TOKEN_PATH
    assert s.default_org_id == "demo"


def test_from_env_values():
    s = Settings.from_env(
        {"DATABASE_URL": "sqlite://", "GMAIL_TOKEN_PATH": "/tmp/x.json", "DEFAULT_ORG_ID": "acme"}
    )
    assert s.require_database_url() == "sqlite://"
    assert s.gmail_token_path == Path("/tmp/x.json")
    assert s.default_org_id == "acme"


def test_default_token_path_is_gitignored_dir():
    assert DEFAULT_TOKEN_PATH.parent.name == ".secrets"
