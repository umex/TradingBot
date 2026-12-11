import pytest

from engine.credentials import MissingCredentialsError, alpaca_paper_credentials

ALPACA_VARS = ["ALPACA_API_KEY", "ALPACA_SECRET_KEY", "APCA_API_KEY_ID", "APCA_API_SECRET_KEY"]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ALPACA_VARS:
        monkeypatch.delenv(name, raising=False)


def test_alpaca_names(monkeypatch):
    monkeypatch.setenv("ALPACA_API_KEY", "key")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "secret")
    assert alpaca_paper_credentials() == ("key", "secret")


def test_apca_names_are_a_fallback(monkeypatch):
    monkeypatch.setenv("APCA_API_KEY_ID", "old-key")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "old-secret")
    assert alpaca_paper_credentials() == ("old-key", "old-secret")


def test_alpaca_names_win_over_apca(monkeypatch):
    monkeypatch.setenv("ALPACA_API_KEY", "key")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "secret")
    monkeypatch.setenv("APCA_API_KEY_ID", "old-key")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "old-secret")
    assert alpaca_paper_credentials() == ("key", "secret")


def test_half_a_pair_is_not_mixed_with_the_other(monkeypatch):
    monkeypatch.setenv("ALPACA_API_KEY", "key")
    monkeypatch.setenv("APCA_API_KEY_ID", "old-key")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "old-secret")
    with pytest.raises(MissingCredentialsError, match="must both be set"):
        alpaca_paper_credentials()


def test_nothing_set():
    with pytest.raises(MissingCredentialsError, match="ALPACA_API_KEY"):
        alpaca_paper_credentials()
