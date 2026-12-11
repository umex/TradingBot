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
    """
    Return the Alpaca paper-trading (key id, secret key) pair from the environment.

    ALPACA_API_KEY / ALPACA_SECRET_KEY are the names Alpaca's CLI and MCP server use. APCA_API_KEY_ID /
    APCA_API_SECRET_KEY (Alpaca's SDKs) are read only when neither of the first two is set, so a key from one
    pair is never matched with a secret from the other.
    """
    key = os.environ.get("ALPACA_API_KEY")
    secret = os.environ.get("ALPACA_SECRET_KEY")

    if key or secret:
        if not key or not secret:
            raise MissingCredentialsError("ALPACA_API_KEY and ALPACA_SECRET_KEY must both be set (see .env.example)")
        return key, secret

    key = os.environ.get("APCA_API_KEY_ID")
    secret = os.environ.get("APCA_API_SECRET_KEY")

    if not key or not secret:
        raise MissingCredentialsError("ALPACA_API_KEY and ALPACA_SECRET_KEY must be set (see .env.example)")

    return key, secret
