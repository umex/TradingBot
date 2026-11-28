import os
import sys
import tkinter as tk
import logging
from engine.connectors.binance_futures import BinanceFuturesClient

from interface.root_component import Root

logger = logging.getLogger()
logger.setLevel(logging.DEBUG)

formatter = logging.Formatter('%(asctime)s %(levelname)s :: %(message)s')
stream_handler = logging.StreamHandler()
stream_handler.setFormatter(formatter)
stream_handler.setLevel(logging.DEBUG)

file_handler = logging.FileHandler('info.log')
file_handler.setFormatter(formatter)
file_handler.setLevel(logging.DEBUG)

logger.addHandler(stream_handler)
logger.addHandler(file_handler)


def load_credentials() -> tuple[str, str]:
    """
    Read the Binance Futures testnet API key pair from the environment.
    See .env.example for the variable names.
    """
    key = os.environ.get("BINANCE_TESTNET_KEY")
    secret = os.environ.get("BINANCE_TESTNET_SECRET")

    if not key or not secret:
        logger.error("BINANCE_TESTNET_KEY and BINANCE_TESTNET_SECRET must be set (see .env.example)")
        sys.exit(1)

    return key, secret


if __name__ == '__main__':

    api_key, api_secret = load_credentials()

    binance = BinanceFuturesClient(api_key, api_secret, testnet=True, futures=True)

    root = Root(binance)
    root.mainloop()
