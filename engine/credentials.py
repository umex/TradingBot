"""
API credentials from the environment. See .env.example for the variable names.
"""

import os
from typing import Tuple


class MissingCredentialsError(RuntimeError):
    """A required credential environment variable is not set."""


def binance_testnet_credentials() -> Tuple[str, str]:
    """Return the Binance Futures testnet (key, secret) pair from the environment."""
    key = os.environ.get("BINANCE_TESTNET_KEY")
    secret = os.environ.get("BINANCE_TESTNET_SECRET")

    if not key or not secret:
        raise MissingCredentialsError("BINANCE_TESTNET_KEY and BINANCE_TESTNET_SECRET must be set (see .env.example)")

    return key, secret


def alpaca_paper_credentials() -> Tuple[str, str]:
    """Return the Alpaca paper-trading (key id, secret key) pair from the environment."""
    key = os.environ.get("APCA_API_KEY_ID")
    secret = os.environ.get("APCA_API_SECRET_KEY")

    if not key or not secret:
        raise MissingCredentialsError("APCA_API_KEY_ID and APCA_API_SECRET_KEY must be set (see .env.example)")

    return key, secret
