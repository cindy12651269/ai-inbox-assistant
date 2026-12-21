from pathlib import Path

import pytest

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


def test_dev_identity_fails_closed():
    import pytest

    assert not Settings.from_env({}).dev_identity_allowed
    assert not Settings.from_env({"DEV_REVIEWER_HEADER_ENABLED": "1"}).dev_identity_allowed
    assert Settings.from_env({"DEV_REVIEWER_HEADER_ENABLED": "true"}).dev_identity_allowed
    assert Settings.from_env({"DEV_REVIEWER_HEADER_ENABLED": "TRUE"}).dev_identity_allowed
    prod = {"DEV_REVIEWER_HEADER_ENABLED": "true", "APP_ENV": "Production"}
    assert not Settings.from_env(prod).dev_identity_allowed

    assert Settings.from_env({}).mail_provider == "fake"
    assert Settings.from_env({"MAIL_PROVIDER": "gmail"}).mail_provider == "gmail"
    with pytest.raises(ValueError):
        Settings.from_env({"MAIL_PROVIDER": "smtp"})
    assert Settings.from_env({}).send_lease_s == 600.0
    with pytest.raises(ValueError, match="at least"):
        Settings.from_env({"SEND_LEASE_SECONDS": "30"})  # shorter than a provider call may take


def test_tesseract_psm_defaults_to_4_and_can_be_set():
    assert Settings.from_env({}).tesseract_psm == 4
    assert Settings.from_env({"TESSERACT_PSM": "6"}).tesseract_psm == 6


def test_tesseract_psm_rejects_other_values():
    with pytest.raises(ValueError, match="TESSERACT_PSM"):
        Settings.from_env({"TESSERACT_PSM": "13"})
