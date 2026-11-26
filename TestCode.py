import tkinter as tk
import logging
from connectors.binance_futures import BinanceFuturesClient

logger = logging.getLogger()
logger.setLevel(logging.INFO)

formatter = logging.Formatter('%(asctime)s %(levelname)s :: %(message)s')
stream_handler = logging.StreamHandler()
stream_handler.setFormatter(formatter)
stream_handler.setLevel(logging.INFO)

file_handler = logging.FileHandler('info.log')
file_handler.setFormatter(formatter)
file_handler.setLevel(logging.DEBUG)

logger.addHandler(stream_handler)
logger.addHandler(file_handler)


if __name__ == '__main__':

    binance_contracts = dict()

    root = tk.Tk()
    root.configure(bg='gray12')

    i = 0
    j = 0

    calibri_font = ('Calibri', 11, "normal")

    for contract in binance_contracts:
        #label_widget = tk.Label(root, text=contract, borderwidth=1, relief=tk.SOLID, width=13)

        label_widget = tk.Label(root, text=contract, bg='gray12', fg='SteelBlue1', relief=tk.SOLID, width=13, font=calibri_font)
        label_widget.grid(row=i, column=j, sticky='ew')

        if i == 10:
            j += 1
            i = 0
        else:
            i += 1

    root.mainloop()


    #print(binance.get_contracts())
    #print(binance.get_bid_ask("BTCUSDT"))
    #print(binance.get_historical_candles("BTCUSDT", "1h"))

    #print(binance.get_balance())

    #print(binance.place_order("BTCUSDT", "BUY", 0.01, "LIMIT", 20000, "GTC"))  #Good til  canceled
    #print(binance.get_order_status("BTCUSDT", 2698948243))
    #print(binance.cancel_order("BTCUSDT",2698948243))
