import tkinter as tk
import logging
from connectors.binance_futures import BinanceFuturesClient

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

if __name__ == '__main__':


    binance = BinanceFuturesClient("YOUR_TESTNET_API_KEY",
                                   "YOUR_TESTNET_API_SECRET",
                                   testnet=True, futures=True)

    root = Root(binance)
    root.mainloop()
